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
    previous_gray = None
    cut_times = []
    edge_density = []
    motion_scores: list[float] = []
    sharpness_scores: list[float] = []
    luminance_scores: list[float] = []
    contrast_scores: list[float] = []
    target_fps = max(float(sample_fps), 0.1)
    coverage_fps = max_frames / max(float(duration_s), 1.0)
    effective_target_fps = min(target_fps, coverage_fps)
    sample_step = max(1, int(round(fps / max(effective_target_fps, 0.1))))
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
            histogram_distance = (
                cv2.compareHist(
                    previous_histogram,
                    histogram,
                    cv2.HISTCMP_BHATTACHARYYA,
                )
                if previous_histogram is not None else None
            )
            is_cut = histogram_distance is not None and histogram_distance > 0.55
            if is_cut:
                cut_times.append(frame_index / fps)
            previous_histogram = histogram

            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(gray, 70, 150)
            density = float(np.mean(edges > 0))
            edge_density.append(density)

            # Dense optical flow is computed on tiny grayscale frames to keep the
            # CPU cost bounded. A cut is excluded because cross-scene flow is not
            # meaningful physical motion.
            motion_score = None
            if previous_gray is not None and not is_cut:
                flow = cv2.calcOpticalFlowFarneback(
                    previous_gray, gray, None,
                    pyr_scale=0.5, levels=2, winsize=9,
                    iterations=2, poly_n=5, poly_sigma=1.1, flags=0,
                )
                magnitude = cv2.magnitude(flow[..., 0], flow[..., 1])
                motion_score = float(np.mean(magnitude))
                motion_scores.append(motion_score)
            previous_gray = gray

            sharpness = float(cv2.Laplacian(gray, cv2.CV_32F).var())
            luminance = float(np.mean(gray) / 255.0)
            contrast = float(np.std(gray) / 255.0)
            sharpness_scores.append(sharpness)
            luminance_scores.append(luminance)
            contrast_scores.append(contrast)

            timestamp_s = frame_index / fps
            frames.append({
                "timestamp_s": timestamp_s,
                "timestamp_ms": int(round(timestamp_s * 1000)),
                "width": width,
                "height": height,
                "edge_density_proxy": density,
                "motion_score_proxy": motion_score,
                "histogram_distance": histogram_distance,
                "is_cut_candidate": is_cut,
                "sharpness_laplacian_variance": sharpness,
                "luminance_mean": luminance,
                "contrast_std": contrast,
            })
        frame_index += 1

    capture.release()
    return {
        "sample_count": len(frames),
        "sample_fps_target": target_fps,
        "sample_fps_effective": fps / sample_step,
        "sampled_frames": frames,
        "cut_times_s": cut_times,
        "cut_rate_per_min": len(cut_times) / max(duration_s / 60, 1e-6),
        "text_area_proxy": float(np.mean(edge_density)) if edge_density else None,
        "person_ratio": None,
        "motion_mean": float(np.mean(motion_scores)) if motion_scores else None,
        "motion_variance": float(np.var(motion_scores)) if motion_scores else None,
        "motion_p95": float(np.percentile(motion_scores, 95)) if motion_scores else None,
        "mean_sharpness_laplacian_variance": (
            float(np.mean(sharpness_scores)) if sharpness_scores else None
        ),
        "mean_luminance": float(np.mean(luminance_scores)) if luminance_scores else None,
        "mean_contrast_std": float(np.mean(contrast_scores)) if contrast_scores else None,
        "note": (
            "Histogram cut candidates, edge-density proxy and low-resolution Farneback "
            "optical-flow motion proxy; no learned shot/person/text detector ran. "
            "Motion values are sensitive to frame sampling and are not action labels."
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
