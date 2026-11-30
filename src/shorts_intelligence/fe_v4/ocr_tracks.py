"""OCR observation collapsing and 9:16 platform safe-zone geometry."""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from statistics import median


SAFE_ZONES = {
    "instagram": {
        "x_min": 40 / 1080,
        "x_max": (1080 - 162) / 1080,
        "y_min": 173 / 1920,
        "y_max": (1920 - 576) / 1920,
    },
    "youtube": {
        "x_min": 40 / 1080,
        "x_max": (1080 - 178) / 1080,
        "y_min": 144 / 1920,
        "y_max": (1920 - 470) / 1920,
    },
}


def classify_safe_zone(
    box: tuple[float, float, float, float],
    platform: str,
) -> tuple[str, bool]:
    if platform not in SAFE_ZONES:
        return "unknown_platform", False

    x1, y1, x2, y2 = box
    if not (0 <= x1 <= x2 <= 1 and 0 <= y1 <= y2 <= 1):
        return "invalid_bbox", False

    zone = SAFE_ZONES[platform]
    if y1 < zone["y_min"]:
        return "top_ui_occluded", True
    if y2 > zone["y_max"]:
        return "bottom_caption_occluded", True
    if x1 < zone["x_min"] or x2 > zone["x_max"]:
        return "side_ui_occluded", True

    center_y = (y1 + y2) / 2
    if center_y < 0.35:
        return "hook_top_safe", False
    if center_y < 0.62:
        return "center_safe", False
    return "lower_sub_safe", False


def _intersection_over_union(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> float:
    x1 = max(left[0], right[0])
    y1 = max(left[1], right[1])
    x2 = min(left[2], right[2])
    y2 = min(left[3], right[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)

    left_area = max(1e-9, (left[2] - left[0]) * (left[3] - left[1]))
    right_area = max(1e-9, (right[2] - right[0]) * (right[3] - right[1]))
    return intersection / (left_area + right_area - intersection)


@dataclass(slots=True)
class OCRTrack:
    track_id: str
    start_ms: int
    end_ms: int
    text: str
    mean_confidence: float
    bbox_norm: tuple[float, float, float, float]
    observation_count: int
    zone_tag: str
    ui_occluded: bool
    readings: list[tuple[str, float]] = field(default_factory=list, repr=False)


def collapse_ocr_tracks(
    observations: list[dict],
    platform: str,
    max_gap_ms: int = 750,
    iou_threshold: float = 0.45,
    text_similarity: float = 0.78,
) -> list[OCRTrack]:
    active = []
    finished = []
    next_id = 0

    for observation in sorted(observations, key=lambda item: int(item["timestamp_ms"])):
        text = " ".join(str(observation.get("text", "")).split())
        confidence = float(observation.get("confidence", 0))
        box = tuple(float(value) for value in observation.get("bbox_norm", (0, 0, 0, 0)))
        if not text or len(box) != 4 or confidence < 0.35:
            continue
        if not (0 <= box[0] <= box[2] <= 1 and 0 <= box[1] <= box[3] <= 1):
            continue

        match = None
        for track in active:
            gap = int(observation["timestamp_ms"]) - track["end_ms"]
            if gap > max_gap_ms:
                continue

            similarity = SequenceMatcher(
                None,
                text.casefold(),
                track["text"].casefold(),
            ).ratio()
            previous_box = track["boxes"][-1]
            centroid_drift = abs(
                (box[1] + box[3] - previous_box[1] - previous_box[3]) / 2
            )
            same_region = _intersection_over_union(box, previous_box) >= iou_threshold
            if (
                same_region and similarity >= 0.60
            ) or (
                similarity >= text_similarity and centroid_drift < 0.08
            ):
                match = track
                break

        if match is None:
            active.append({
                "id": next_id,
                "start_ms": int(observation["timestamp_ms"]),
                "end_ms": int(observation["timestamp_ms"]),
                "text": text,
                "readings": [(text, confidence)],
                "boxes": [box],
            })
            next_id += 1
        else:
            match["end_ms"] = int(observation["timestamp_ms"])
            match["readings"].append((text, confidence))
            match["boxes"].append(box)
            match["text"] = max(match["readings"], key=lambda item: item[1])[0]

        now_ms = int(observation["timestamp_ms"])
        still_active = []
        for track in active:
            if now_ms - track["end_ms"] > max_gap_ms:
                finished.append(track)
            else:
                still_active.append(track)
        active = still_active

    results = []
    for track in finished + active:
        boxes = track["boxes"]
        median_box = tuple(
            float(median([box[index] for box in boxes]))
            for index in range(4)
        )
        mean_confidence = sum(
            score for _, score in track["readings"]
        ) / len(track["readings"])
        zone, occluded = classify_safe_zone(median_box, platform)
        results.append(OCRTrack(
            track_id=f"ocr_{track['id']:05d}",
            start_ms=track["start_ms"],
            end_ms=track["end_ms"],
            text=track["text"],
            mean_confidence=mean_confidence,
            bbox_norm=median_box,
            observation_count=len(boxes),
            zone_tag=zone,
            ui_occluded=occluded,
            readings=track["readings"],
        ))

    return sorted(results, key=lambda track: track.start_ms)
