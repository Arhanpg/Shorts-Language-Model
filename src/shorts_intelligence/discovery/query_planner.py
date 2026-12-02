"""Persistent, locale-aware query planning for short-form video discovery.

Search engines return ranked samples, not random samples of the platform. This
planner improves coverage by rotating topics, languages and regions across runs,
and by remembering the most recent use of each exact query/locale tuple.
"""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any


@dataclass(frozen=True, slots=True)
class SearchQuery:
    platform: str
    query: str
    language: str
    region: str
    strategy: str

    @property
    def key(self) -> str:
        raw = "|".join(
            (
                self.platform,
                self.query.casefold().strip(),
                self.language.casefold(),
                self.region.casefold(),
                self.strategy,
            )
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


_YOUTUBE_LOCALE_TERMS: dict[tuple[str, str], tuple[str, ...]] = {
    # English is one language stratum across three regions; the scheduler groups
    # these regions together so English does not receive triple allocation.
    ("en", "IN"): (
        "cricket", "comedy", "memes", "cooking", "technology", "education",
        "facts", "gaming", "dance", "music", "fitness", "travel",
    ),
    ("en", "US"): (
        "comedy", "gaming", "science", "diy", "cooking", "fitness",
        "pets", "technology", "music", "basketball", "football", "storytelling",
    ),
    ("en", "GB"): (
        "comedy", "football", "cooking", "gaming", "history", "science",
        "travel", "music", "fitness", "technology",
    ),

    # India's 22 scheduled languages. Native-script and romanized/topic-labelled
    # terms are mixed where that improves discoverability on global indexes.
    ("as", "IN"): (
        "অসমীয়া কমেডি", "অসমীয়া ক্ৰিকেট", "অসমীয়া ৰন্ধন",
        "অসমীয়া শিক্ষা", "অসমীয়া তথ্য", "Assamese songs",
    ),
    ("bn", "IN"): (
        "বাংলা কমেডি", "বাংলা ক্রিকেট", "বাংলা রান্না",
        "বাংলা শিক্ষা", "বাংলা তথ্য", "বাংলা প্রযুক্তি",
    ),
    ("brx", "IN"): (
        "बड़ो कॉमेडी", "बड़ो गीत", "बड़ो कहानी",
        "Bodo comedy", "Bodo songs", "Bodo education",
    ),
    ("doi", "IN"): (
        "डोगरी हास्य", "डोगरी गीत", "डोगरी कहानी",
        "Dogri comedy", "Dogri songs", "Dogri education",
    ),
    ("gu", "IN"): (
        "ગુજરાતી કોમેડી", "ગુજરાતી ક્રિકેટ", "ગુજરાતી રસોઈ",
        "ગુજરાતી શિક્ષણ", "ગુજરાતી માહિતી", "ગુજરાતી ટેકનોલોજી",
    ),
    ("hi", "IN"): (
        "हिंदी कॉमेडी", "क्रिकेट", "ज्ञान और रोचक तथ्य", "खाना बनाना",
        "टेक्नोलॉजी", "मोटिवेशन", "डांस", "गेमिंग", "शिक्षा", "कहानी",
        "फिटनेस", "फिल्म",
    ),
    ("kn", "IN"): (
        "ಕನ್ನಡ ಹಾಸ್ಯ", "ಕನ್ನಡ ಕ್ರಿಕೆಟ್", "ಕನ್ನಡ ಮಾಹಿತಿ", "ಕನ್ನಡ ಅಡುಗೆ",
        "ಕನ್ನಡ ಶಿಕ್ಷಣ", "ಕನ್ನಡ ತಂತ್ರಜ್ಞಾನ", "ಕನ್ನಡ ಕಥೆಗಳು",
        "Kannada comedy", "Kannada songs",
    ),
    ("ks", "IN"): (
        "کٲشُر مزاح", "کٲشُر گیت", "کٲشُر کِتھ",
        "Kashmiri comedy", "Kashmiri songs", "Kashmiri stories",
    ),
    ("kok", "IN"): (
        "कोंकणी विनोद", "कोंकणी गाणी", "कोंकणी कथा",
        "Konkani comedy", "Konkani songs", "Konkani stories",
    ),
    ("mai", "IN"): (
        "मैथिली हास्य", "मैथिली गीत", "मैथिली कथा",
        "मैथिली शिक्षा", "Maithili comedy", "Maithili songs",
    ),
    ("mni", "IN"): (
        "ꯃꯩꯇꯩ ꯀꯝꯦꯗꯤ", "ꯃꯩꯇꯩ ꯂꯥꯢꯔꯤꯀꯤ",
        "মণিপুরি কমেডি", "Manipuri comedy", "Manipuri songs", "Manipuri education",
    ),
    ("ml", "IN"): (
        "മലയാളം കോമഡി", "മലയാളം ക്രിക്കറ്റ്", "മലയാളം പാചകം",
        "മലയാളം വിദ്യാഭ്യാസം", "മലയാളം വിവരങ്ങൾ", "മലയാളം സാങ്കേതികവിദ്യ",
    ),
    ("mr", "IN"): (
        "मराठी कॉमेडी", "मराठी विनोद", "क्रिकेट", "मराठी माहिती",
        "मराठी पाककला", "मराठी प्रेरणा", "शिक्षण", "प्रवास",
    ),
    ("ne", "IN"): (
        "नेपाली हास्य", "नेपाली क्रिकेट", "नेपाली खाना",
        "नेपाली शिक्षा", "नेपाली जानकारी", "Nepali songs",
    ),
    ("or", "IN"): (
        "ଓଡ଼ିଆ କମେଡି", "ଓଡ଼ିଆ କ୍ରିକେଟ", "ଓଡ଼ିଆ ରନ୍ଧଣ",
        "ଓଡ଼ିଆ ଶିକ୍ଷା", "ଓଡ଼ିଆ ତଥ୍ୟ", "ଓଡ଼ିଆ ପ୍ରଯୁକ୍ତି",
    ),
    ("pa", "IN"): (
        "ਪੰਜਾਬੀ ਕਾਮੇਡੀ", "ਪੰਜਾਬੀ ਕ੍ਰਿਕਟ", "ਪੰਜਾਬੀ ਰਸੋਈ",
        "ਪੰਜਾਬੀ ਸਿੱਖਿਆ", "ਪੰਜਾਬੀ ਜਾਣਕਾਰੀ", "ਪੰਜਾਬੀ ਗੀਤ",
    ),
    ("sa", "IN"): (
        "संस्कृत हास्यम्", "संस्कृत गीतानि", "संस्कृत कथाः",
        "संस्कृत शिक्षा", "संस्कृत विज्ञानम्", "Sanskrit learning",
    ),
    ("sat", "IN"): (
        "ᱥᱟᱱᱛᱟᱲᱤ ᱜᱤᱛ", "ᱥᱟᱱᱛᱟᱲᱤ ᱱᱟᱪ",
        "Santali comedy", "Santali songs", "Santali stories", "Santali education",
    ),
    ("sd", "IN"): (
        "سنڌي مزاح", "سنڌي گيت", "سنڌي تعليم",
        "Sindhi comedy", "Sindhi songs", "Sindhi stories",
    ),
    ("ta", "IN"): (
        "தமிழ் நகைச்சுவை", "தமிழ் கிரிக்கெட்", "தமிழ் சமையல்",
        "தமிழ் தகவல்", "தமிழ் கல்வி", "தமிழ் தொழில்நுட்பம்",
        "தமிழ் நடனம்", "தமிழ் கதை",
    ),
    ("te", "IN"): (
        "తెలుగు కామెడీ", "తెలుగు క్రికెట్", "తెలుగు వంటలు",
        "తెలుగు సమాచారం", "తెలుగు విద్య", "తెలుగు టెక్నాలజీ",
        "తెలుగు డాన్స్", "తెలుగు కథలు",
    ),
    ("ur", "IN"): (
        "اردو مزاح", "اردو کہانیاں", "اردو تعلیم",
        "اردو ٹیکنالوجی", "Urdu poetry", "Urdu comedy",
    ),

    # Additional international strata remain supported, but do not receive a
    # larger query budget than any Indian language or English.
    ("es", "ES"): (
        "comedia", "futbol", "cocina", "videojuegos", "ciencia",
        "curiosidades", "baile", "viajes", "mascotas", "tecnologia",
    ),
    ("pt", "BR"): (
        "comedia", "futebol", "culinaria", "games", "curiosidades",
        "danca", "viagem", "animais", "tecnologia", "educacao",
    ),
    ("id", "ID"): (
        "komedi", "sepak bola", "memasak", "game", "fakta menarik",
        "tarian", "perjalanan", "teknologi", "pendidikan",
    ),
}


def build_youtube_hashtag_pool(
    custom_queries: list[str] | None = None,
) -> list[SearchQuery]:
    """Build independent Shorts-shelf sources from topic tags.

    Hashtag shelves complement text search; they are not treated as a complete
    or unbiased catalogue. Custom queries are converted into conservative tags.
    """
    topics: list[tuple[str, str, str]] = []
    if custom_queries:
        for phrase in custom_queries:
            normalized = re.sub(r"[^\w]", "", phrase.casefold())
            if normalized and normalized not in {"shorts", "viral", "trending"}:
                topics.append(("en", "IN", normalized[:48]))
    else:
        for (language, region), terms in _YOUTUBE_LOCALE_TERMS.items():
            for term in terms:
                normalized = re.sub(r"[^\w]", "", term.casefold())
                if normalized:
                    topics.append((language, region, normalized[:48]))

    queries = [
        SearchQuery(
            platform="youtube",
            query=tag,
            language=language,
            region=region,
            strategy="hashtag_shorts_shelf",
        )
        for language, region, tag in topics
    ]
    return _unique_queries(queries)


def build_youtube_query_pool(custom_queries: list[str] | None = None) -> list[SearchQuery]:
    """Build a broad query pool; selection fairness is enforced per language later."""
    if custom_queries:
        queries = [
            SearchQuery(
                platform="youtube",
                query=value.strip(),
                language="und",
                region="IN",
                strategy="user",
            )
            for value in custom_queries
            if value.strip()
        ]
        return _unique_queries(queries)

    queries: list[SearchQuery] = []
    for (language, region), topics in _YOUTUBE_LOCALE_TERMS.items():
        for topic in topics:
            queries.append(
                SearchQuery(
                    platform="youtube",
                    query=f"{topic} shorts",
                    language=language,
                    region=region,
                    strategy="localized_topic",
                )
            )
    return _unique_queries(queries)

def build_instagram_query_pool(
    custom_queries: list[str] | None = None,
    *,
    default_region: str = "in-en",
) -> list[SearchQuery]:
    """Build a region-aware Reels query pool covering all configured languages."""
    if custom_queries:
        return _unique_queries(
            [
                SearchQuery(
                    "instagram",
                    q.strip(),
                    default_region.split("-", maxsplit=1)[-1],
                    default_region,
                    "user",
                )
                for q in custom_queries
                if q.strip()
            ]
        )

    result: list[SearchQuery] = []
    for (language, country), terms in _YOUTUBE_LOCALE_TERMS.items():
        region = f"{country.lower()}-{language}"
        for term in terms:
            result.append(
                SearchQuery(
                    platform="instagram",
                    query=f"site:instagram.com/reel/ {term} reels",
                    language=language,
                    region=region,
                    strategy="localized_index",
                )
            )
    return _unique_queries(result)

def _unique_queries(queries: list[SearchQuery]) -> list[SearchQuery]:
    seen: set[str] = set()
    unique: list[SearchQuery] = []
    for query in queries:
        if not query.query or query.key in seen:
            continue
        seen.add(query.key)
        unique.append(query)
    return unique


def _parse_history_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _take_language_balanced(
    candidates: list[SearchQuery],
    limit: int,
    *,
    all_queries: list[SearchQuery],
    history: dict[str, str],
    rng: random.Random | random.SystemRandom,
    score: Any | None = None,
) -> list[SearchQuery]:
    """Take queries round-robin by language, then by region.

    Language is the fairness unit, not the number of query strings available.
    For example, three English regions still share one language allocation.
    Least-recently-served languages are selected first so small per-run budgets
    rotate across the complete language set over successive runs.
    """
    if limit <= 0 or not candidates:
        return []

    def group_last_use(items: list[SearchQuery]) -> datetime | None:
        timestamps = [
            parsed
            for item in items
            if (parsed := _parse_history_timestamp(history.get(item.key))) is not None
        ]
        return max(timestamps) if timestamps else None

    all_by_language: dict[str, list[SearchQuery]] = {}
    for item in all_queries:
        all_by_language.setdefault(item.language.casefold() or "und", []).append(item)

    grouped: dict[str, dict[str, list[SearchQuery]]] = {}
    for item in candidates:
        language = item.language.casefold() or "und"
        region = item.region.casefold() or "ZZ"
        grouped.setdefault(language, {}).setdefault(region, []).append(item)

    language_order = list(grouped)
    rng.shuffle(language_order)
    language_order.sort(
        key=lambda language: (
            group_last_use(all_by_language.get(language, grouped[language])) is not None,
            group_last_use(all_by_language.get(language, grouped[language]))
            or datetime.min.replace(tzinfo=UTC),
        )
    )

    region_queues: dict[str, dict[str, list[SearchQuery]]] = {}
    region_order: dict[str, list[str]] = {}
    for language, regions in grouped.items():
        region_queues[language] = {}
        region_names = list(regions)
        rng.shuffle(region_names)
        region_names.sort(
            key=lambda region: (
                group_last_use(
                    [
                        item for item in all_by_language.get(language, grouped[language])
                        if item.region.casefold() == region
                    ]
                ) is not None,
                group_last_use(
                    [
                        item for item in all_by_language.get(language, grouped[language])
                        if item.region.casefold() == region
                    ]
                ) or datetime.min.replace(tzinfo=UTC),
            )
        )
        region_order[language] = region_names
        for region, items in regions.items():
            ordered = list(items)
            rng.shuffle(ordered)
            if score is not None:
                ordered.sort(key=score, reverse=True)
            region_queues[language][region] = ordered

    selected: list[SearchQuery] = []
    region_cursor = {language: 0 for language in language_order}
    while len(selected) < limit:
        progressed = False
        for language in language_order:
            active_regions = [
                region for region in region_order[language]
                if region_queues[language][region]
            ]
            if not active_regions:
                continue
            cursor = region_cursor[language] % len(active_regions)
            region = active_regions[cursor]
            region_cursor[language] += 1
            selected.append(region_queues[language][region].pop(0))
            progressed = True
            if len(selected) >= limit:
                break
        if not progressed:
            break
    return selected


def select_due_queries(
    queries: list[SearchQuery],
    history: dict[str, str],
    *,
    limit: int,
    cooldown_days: int,
    rng: random.Random | random.SystemRandom,
    performance: dict[str, dict[str, int]] | None = None,
    now: datetime | None = None,
) -> list[SearchQuery]:
    """Select cooldown-eligible queries with equal language-level opportunity.

    Fresh queries remain the exploration pool and productive due queries remain
    the exploitation pool. Each pool is selected round-robin by language and
    region, preventing languages with larger query dictionaries from consuming
    a disproportionate share of a bounded run.
    """
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=max(0, cooldown_days))
    never_used: list[SearchQuery] = []
    due: list[SearchQuery] = []

    for query in queries:
        parsed = _parse_history_timestamp(history.get(query.key))
        if parsed is None:
            never_used.append(query)
        elif parsed <= cutoff:
            due.append(query)

    observations = performance or {}

    def yield_score(query: SearchQuery) -> tuple[float, int, int]:
        stats = observations.get(query.key, {})
        raw = max(0, int(stats.get("raw_results", 0)))
        candidates_count = max(0, int(stats.get("candidate_count", 0)))
        runs = max(1, int(stats.get("run_count", 1)))
        value = (candidates_count * 4.0 + min(raw, 50) * 0.1) / (runs ** 0.25)
        return value, candidates_count, raw

    limit = max(0, limit)
    if limit == 0:
        return []
    if not never_used:
        return _take_language_balanced(
            due, limit, all_queries=queries, history=history, rng=rng,
            score=yield_score,
        )
    if not due:
        return _take_language_balanced(
            never_used, limit, all_queries=queries, history=history, rng=rng,
        )

    # Preserve the existing 70/30 exploration/exploitation contract while
    # applying the same language fairness to both selections.
    exploration_slots = max(1, int(limit * 0.7))
    exploitation_slots = limit - exploration_slots
    selected = _take_language_balanced(
        never_used, exploration_slots, all_queries=queries, history=history, rng=rng,
    )
    selected.extend(
        _take_language_balanced(
            due, exploitation_slots, all_queries=queries, history=history, rng=rng,
            score=yield_score,
        )
    )
    if len(selected) < limit:
        selected_keys = {item.key for item in selected}
        remaining = [
            item for item in never_used + due if item.key not in selected_keys
        ]
        selected.extend(
            _take_language_balanced(
                remaining, limit - len(selected), all_queries=queries,
                history=history, rng=rng, score=yield_score,
            )
        )
    return selected[:limit]
