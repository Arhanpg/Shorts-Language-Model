"""Low-cost media triage. Heuristic signals are named as proxies, not model outputs."""
from __future__ import annotations

import importlib
import json
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np


def _fraction(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        numerator, denominator = value.split("/", 1)
        return float(numerator) / float(denominator) if float(denominator) else None
    except (ValueError, TypeError):
        return None


def ffprobe(path: Path | str) -> dict[str, Any]:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_streams", "-show_format",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((item for item in streams if item.get("codec_type") == "video"), {})
    audio = next((item for item in streams if item.get("codec_type") == "audio"), {})
    format_data = data.get("format", {})
    duration = float(video.get("duration") or format_data.get("duration") or 0)
    rotation = 0
    for side_data in video.get("side_data_list", []):
        if "rotation" in side_data:
            rotation = int(side_data["rotation"]) % 360
    return {
        "duration_s": duration,
        "duration_ms": int(round(duration * 1000)),
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "codec": video.get("codec_name"),
        "fps": _fraction(video.get("avg_frame_rate")),
        "rotation": rotation,
        "audio_present": bool(audio),
        "audio_codec": audio.get("codec_name"),
        "format": format_data.get("format_name"),
        "bit_rate": int(format_data.get("bit_rate") or 0),
    }


def probe_visual(
    path: Path | str,
    duration_s: float,
    sample_fps: float = 1.0,
    max_frames: int = 48,
) -> dict[str, Any]:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"OpenCV could not open video: {path}")

    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    frames = []
    previous_histogram = None
    cut_times = []
    edge_density = []
    sample_step = max(1, int(round(fps / max(sample_fps, 0.1))))
    frame_index = 0

    while len(frames) < max_frames:
        success, frame = capture.read()
        if not success:
            break
        if frame_index % sample_step == 0:
            height, width = frame.shape[:2]
            small = cv2.resize(frame, (96, 54))
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            histogram = cv2.calcHist(
                [hsv], [0, 1], None, [16, 16], [0, 180, 0, 256]
            )
            if (
                previous_histogram is not None
                and cv2.compareHist(
                    previous_histogram,
                    histogram,
                    cv2.HISTCMP_BHATTACHARYYA,
                ) > 0.55
            ):
                cut_times.append(frame_index / fps)
            previous_histogram = histogram

            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(gray, 70, 150)
            density = float(np.mean(edges > 0))
            edge_density.append(density)
            timestamp_s = frame_index / fps
            frames.append({
                "timestamp_s": timestamp_s,
                "timestamp_ms": int(round(timestamp_s * 1000)),
                "width": width,
                "height": height,
                "edge_density_proxy": density,
            })
        frame_index += 1

    capture.release()
    return {
        "sample_count": len(frames),
        "sampled_frames": frames,
        "cut_times_s": cut_times,
        "cut_rate_per_min": len(cut_times) / max(duration_s / 60, 1e-6),
        "text_area_proxy": float(np.mean(edge_density)) if edge_density else None,
        "person_ratio": None,
        "motion_variance": None,
        "note": (
            "Histogram cut candidates and edge-density proxy only; "
            "no learned shot/person/text detector ran."
        ),
    }


def probe_audio(path: Path | str) -> dict[str, Any]:
    try:
        audio_library = importlib.import_module("av")
    except ImportError:
        return {
            "status": "unavailable",
            "rms_samples": [],
            "speech_ratio": None,
            "music_ratio": None,
            "overlap_ratio": None,
            "note": "PyAV is not installed.",
        }

    container = audio_library.open(str(path))
    stream = next(
        (item for item in container.streams if item.type == "audio"),
        None,
    )
    if stream is None:
        container.close()
        return {
            "status": "skipped",
            "rms_samples": [],
            "speech_ratio": None,
            "music_ratio": None,
            "overlap_ratio": None,
            "note": "No audio stream was present.",
        }

    rms_samples = []
    try:
        for frame in container.decode(stream):
            audio_array = frame.to_ndarray().astype(np.float32).reshape(-1)
            if not len(audio_array):
                continue
            value = float(np.sqrt(np.mean(audio_array * audio_array) + 1e-12))
            if frame.pts is not None:
                timestamp = float(frame.pts * stream.time_base)
            else:
                timestamp = rms_samples[-1][0] + 0.1 if rms_samples else 0.0
            rms_samples.append((round(timestamp, 3), value))
    finally:
        container.close()

    status = "partial" if rms_samples else "unavailable"
    return {
        "status": status,
        "rms_samples": rms_samples,
        "speech_ratio": None,
        "music_ratio": None,
        "overlap_ratio": None,
        "note": (
            "RMS envelope only; speech/music classification requires "
            "a validated acoustic classifier."
        ),
    }
