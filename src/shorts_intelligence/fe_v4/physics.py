"""Deterministic short-form temporal and cross-modal measurements."""
from __future__ import annotations

import math
import re
from typing import Any, Iterable


def _nearest_errors(left: list[float], right: list[float]) -> list[float]:
    return [min(abs(x-y) for y in right) for x in left] if left and right else []


def cut_beat_sync(cuts_s: Iterable[float], beats_s: Iterable[float], tolerance_s: float = .075) -> dict[str, Any]:
    cuts, beats = sorted(map(float,cuts_s)), sorted(map(float,beats_s))
    errors = _nearest_errors(cuts, beats)
    if not errors:
        return {"status":"unavailable","precision":None,"recall":None,"f1":None,"median_error_ms":None}
    matched = sum(e <= tolerance_s for e in errors)
    precision = matched / len(cuts)
    beat_matched = sum(any(abs(beat-cut)<=tolerance_s for cut in cuts) for beat in beats)
    recall = beat_matched / max(len(beats),1)
    f1 = 2*precision*recall/(precision+recall) if precision+recall else 0.0
    errors.sort()
    mid=len(errors)//2
    med=errors[mid] if len(errors)%2 else (errors[mid-1]+errors[mid])/2
    return {"status":"complete","precision":round(precision,4),"recall":round(recall,4),
            "f1":round(f1,4),"median_error_ms":round(med*1000,2),"matched_cuts":matched}


def hook_physics(duration_s: float, cuts_s: Iterable[float],
                 speech_events: list[dict[str,Any]]|None=None,
                 ocr_events: list[dict[str,Any]]|None=None,
                 audio_rms: list[tuple[float,float]]|None=None) -> dict[str,Any]:
    end=min(max(float(duration_s),0),3.0)
    cuts=sorted(float(t) for t in cuts_s if 0<=float(t)<=end)
    speech=[x for x in (speech_events or []) if 0<=float(x.get("start_s",0))<=end]
    text=[x for x in (ocr_events or []) if 0<=float(x.get("start_s",0))<=end]
    jump=None
    if audio_rms and len(audio_rms)>=2:
        vals=[max(float(v),1e-9) for _,v in audio_rms]
        jump=round(20*math.log10(vals[0])-20*math.log10(sum(vals[1:])/len(vals[1:])),2)
    return {"window_seconds":end,"cuts_0_3s":len(cuts),"first_cut_s":cuts[0] if cuts else None,
            "first_speech_s":min((float(x["start_s"]) for x in speech),default=None),
            "first_text_s":min((float(x["start_s"]) for x in text),default=None),
            "audio_onset_db_jump":jump,"status":"complete" if speech_events is not None and ocr_events is not None else "partial"}


def semantic_overlap(asr_text: str, ocr_text: str) -> dict[str,Any]:
    def tokens(text: str) -> set[str]:
        return {t for t in re.findall(r"\w+",text.casefold()) if len(t)>1}
    a,b=tokens(asr_text),tokens(ocr_text)
    if not a or not b:
        return {"status":"unavailable","jaccard":None,"type":"unknown"}
    score=len(a&b)/len(a|b)
    return {"status":"complete","jaccard":round(score,4),
            "type":"caption_mirror" if score>=.70 else "complementary_or_contrast","shared_terms":sorted(a&b)[:30]}


def compile_events(events: list[dict[str,Any]], duration_ms: int) -> list[dict[str,Any]]:
    if duration_ms<0:
        raise ValueError("duration_ms must be non-negative")
    output=[]; seen=set()
    for event in events:
        start,end=int(event["start_ms"]),int(event["end_ms"])
        if start<0 or end<start or end>duration_ms:
            raise ValueError(f"Event outside media timeline: {event.get('event_id')}")
        confidence=float(event.get("confidence",0))
        if not 0<=confidence<=1:
            raise ValueError("event confidence must be within [0, 1]")
        event_id=str(event["event_id"])
        if event_id in seen:
            raise ValueError(f"duplicate event_id: {event_id}")
        seen.add(event_id); output.append(dict(event))
    return sorted(output,key=lambda e:(e["start_ms"],e["end_ms"],e.get("modality",""),e["event_id"]))
