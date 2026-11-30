"""Transparent soft archetype routing; never claims a model ran if it did not."""
from __future__ import annotations

from .contracts import RouteDecision


def _clip01(value: float | None) -> float:
    return max(0.0, min(1.0, float(value or 0.0)))


def route_archetype(
    *,
    speech_ratio: float | None,
    music_ratio: float | None,
    speech_music_overlap: float | None,
    cut_rate_per_min: float | None,
    text_area_ratio: float | None,
    person_ratio: float | None,
    motion_variance: float | None,
) -> RouteDecision:
    """Rule-based mixture, not a trained classifier.

    Primary remains unknown when no speech, music, or person detector exists.
    Histogram/edge proxies alone cannot establish an archetype.
    """
    speech = _clip01(speech_ratio)
    music = _clip01(music_ratio)
    overlap = _clip01(speech_music_overlap)
    text = _clip01(text_area_ratio)
    person = _clip01(person_ratio)
    motion = _clip01(motion_variance)
    cuts = max(0.0, float(cut_rate_per_min or 0.0))

    scores = {
        "talking_head": 0.15 + 1.4 * speech * (1 - overlap) * (1 - min(cuts / 40, 1)),
        "motivational_edit": 0.10 + 1.2 * speech * overlap + 0.25 * min(cuts / 30, 1),
        "dance_music": 0.10 + 1.1 * music * person * motion * (1 - min(speech, 0.8)),
        "visual_montage": 0.10 + 0.75 * (1 - speech) * min(cuts / 25, 1)
        + 0.35 * music * (1 - person),
        "text_meme": 0.10 + 1.8 * text * (1 - min(speech, 0.8)),
    }
    total = sum(scores.values())
    probabilities = {
        key: round(value / total, 8)
        for key, value in scores.items()
    }
    lane_scores = {
        "asr": speech,
        "music": music,
        "dense_ocr": text,
        "pose": person * motion,
        "vlm": max(text, person, motion, min(cuts / 30, 1)),
    }
    activated = [
        "triage",
        "short_form_physics",
        *[lane for lane, value in lane_scores.items() if value >= 0.2],
    ]
    gated = [
        lane
        for lane, value in lane_scores.items()
        if value < 0.2
    ]
    has_semantic_probe = any(
        value is not None
        for value in (speech_ratio, music_ratio, person_ratio)
    )
    primary = max(probabilities, key=probabilities.get) if has_semantic_probe else "unknown"
    reasons = [
        f"speech_ratio={speech:.2f}",
        f"music_ratio={music:.2f}",
        f"speech_music_overlap={overlap:.2f}",
        f"cut_rate_per_min={cuts:.1f}",
        f"edge_density_proxy={text:.2f}",
        f"person_ratio={person:.2f}",
        f"motion_variance={motion:.2f}",
        (
            "primary_unknown_insufficient_semantic_probes"
            if primary == "unknown"
            else "rule_based_primary_unvalidated"
        ),
    ]
    return RouteDecision(probabilities, primary, activated, gated, reasons)
