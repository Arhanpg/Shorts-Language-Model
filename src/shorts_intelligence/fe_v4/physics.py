"""Deterministic short-form temporal and cross-modal measurements."""
from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any


def _nearest_errors(left: list[float], right: list[float]) -> list[float]:
    if not left or not right:
        return []
    return [min(abs(value - candidate) for candidate in right) for value in left]


def cut_beat_sync(
    cuts_s: Iterable[float],
    beats_s: Iterable[float],
    tolerance_s: float = 0.075,
) -> dict[str, Any]:
    cuts = sorted(float(value) for value in cuts_s)
    beats = sorted(float(value) for value in beats_s)
    errors = _nearest_errors(cuts, beats)
    if not errors:
        return {
            "status": "unavailable",
            "precision": None,
            "recall": None,
            "f1": None,
            "median_error_ms": None,
        }

    matched_cuts = sum(error <= tolerance_s for error in errors)
    precision = matched_cuts / len(cuts)
    matched_beats = sum(
        any(abs(beat - cut) <= tolerance_s for cut in cuts)
        for beat in beats
    )
    recall = matched_beats / max(len(beats), 1)
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0
    )
    errors.sort()
    middle = len(errors) // 2
    median_error = (
        errors[middle]
        if len(errors) % 2
        else (errors[middle - 1] + errors[middle]) / 2
    )
    return {
        "status": "complete",
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "median_error_ms": round(median_error * 1000, 2),
        "matched_cuts": matched_cuts,
    }


def hook_physics(
    duration_s: float,
    cuts_s: Iterable[float],
    speech_events: list[dict[str, Any]] | None = None,
    ocr_events: list[dict[str, Any]] | None = None,
    audio_rms: list[tuple[float, float]] | None = None,
) -> dict[str, Any]:
    window_end = min(max(float(duration_s), 0.0), 3.0)
    cuts = sorted(
        float(timestamp)
        for timestamp in cuts_s
        if 0 <= float(timestamp) <= window_end
    )
    speech = [
        event
        for event in (speech_events or [])
        if 0 <= float(event.get("start_s", 0)) <= window_end
    ]
    text = [
        event
        for event in (ocr_events or [])
        if 0 <= float(event.get("start_s", 0)) <= window_end
    ]

    onset_jump = None
    if audio_rms and len(audio_rms) >= 2:
        values = [max(float(value), 1e-9) for _, value in audio_rms]
        first_db = 20 * math.log10(values[0])
        rest_db = 20 * math.log10(sum(values[1:]) / len(values[1:]))
        onset_jump = round(first_db - rest_db, 2)

    return {
        "window_seconds": window_end,
        "cuts_0_3s": len(cuts),
        "first_cut_s": cuts[0] if cuts else None,
        "first_speech_s": min(
            (float(event["start_s"]) for event in speech),
            default=None,
        ),
        "first_text_s": min(
            (float(event["start_s"]) for event in text),
            default=None,
        ),
        "audio_onset_db_jump": onset_jump,
        "status": (
            "complete"
            if speech_events is not None and ocr_events is not None
            else "partial"
        ),
    }


def semantic_overlap(asr_text: str, ocr_text: str) -> dict[str, Any]:
    def tokens(text: str) -> set[str]:
        return {
            token
            for token in re.findall(r"\w+", text.casefold())
            if len(token) > 1
        }

    speech_tokens = tokens(asr_text)
    visual_tokens = tokens(ocr_text)
    if not speech_tokens or not visual_tokens:
        return {"status": "unavailable", "jaccard": None, "type": "unknown"}

    score = len(speech_tokens & visual_tokens) / len(speech_tokens | visual_tokens)
    return {
        "status": "complete",
        "jaccard": round(score, 4),
        "type": (
            "caption_mirror"
            if score >= 0.70
            else "complementary_or_contrast"
        ),
        "shared_terms": sorted(speech_tokens & visual_tokens)[:30],
    }


def compile_events(
    events: list[dict[str, Any]],
    duration_ms: int,
) -> list[dict[str, Any]]:
    if duration_ms < 0:
        raise ValueError("duration_ms must be non-negative")

    output = []
    seen_ids = set()
    for event in events:
        start_ms = int(event["start_ms"])
        end_ms = int(event["end_ms"])
        if start_ms < 0 or end_ms < start_ms or end_ms > duration_ms:
            raise ValueError(f"Event outside media timeline: {event.get('event_id')}")

        confidence = float(event.get("confidence", 0))
        if not 0 <= confidence <= 1:
            raise ValueError("event confidence must be within [0, 1]")

        event_id = str(event["event_id"])
        if event_id in seen_ids:
            raise ValueError(f"duplicate event_id: {event_id}")
        seen_ids.add(event_id)
        output.append(dict(event))

    return sorted(
        output,
        key=lambda event: (
            event["start_ms"],
            event["end_ms"],
            event.get("modality", ""),
            event["event_id"],
        ),
    )
