from __future__ import annotations

import cv2
import numpy as np

from shorts_intelligence.fe_v4.triage import probe_visual


class MovingShapeCapture:
    def __init__(self, _path):
        self.frames = []
        for index in range(40):
            frame = np.zeros((108, 192, 3), dtype=np.uint8)
            x = 10 + (index // 5) * 2
            cv2.rectangle(frame, (x, 32), (x + 20, 76), (255, 255, 255), -1)
            self.frames.append(frame)
        self.index = 0
        self.released = False

    def isOpened(self):
        return True

    def get(self, prop):
        return 10.0 if prop == cv2.CAP_PROP_FPS else 0.0

    def read(self):
        if self.index >= len(self.frames):
            return False, None
        frame = self.frames[self.index]
        self.index += 1
        return True, frame

    def release(self):
        self.released = True


def test_probe_visual_exports_optical_flow_and_frame_quality(monkeypatch):
    capture = MovingShapeCapture("moving.mp4")
    monkeypatch.setattr(cv2, "VideoCapture", lambda _path: capture)

    result = probe_visual(
        "moving.mp4",
        duration_s=4.0,
        sample_fps=2.0,
        max_frames=8,
    )

    assert capture.released is True
    assert result["sample_count"] == 8
    assert result["motion_mean"] is not None
    assert result["motion_mean"] > 0
    assert result["motion_variance"] is not None
    assert result["mean_sharpness_laplacian_variance"] > 0
    assert 0 <= result["mean_luminance"] <= 1
    assert 0 <= result["mean_contrast_std"] <= 1
    assert result["person_ratio"] is None
    assert "are not action labels" in result["note"]



class LongStaticCapture:
    def __init__(self, _path):
        self.index = 0
        self.released = False

    def isOpened(self):
        return True

    def get(self, prop):
        return 10.0 if prop == cv2.CAP_PROP_FPS else 0.0

    def read(self):
        if self.index >= 1000:
            return False, None
        self.index += 1
        return True, np.zeros((54, 96, 3), dtype=np.uint8)

    def release(self):
        self.released = True


def test_probe_visual_adapts_sampling_to_cover_long_clips(monkeypatch):
    capture = LongStaticCapture("long.mp4")
    monkeypatch.setattr(cv2, "VideoCapture", lambda _path: capture)

    result = probe_visual(
        "long.mp4",
        duration_s=100.0,
        sample_fps=2.0,
        max_frames=10,
    )

    timestamps = [frame["timestamp_s"] for frame in result["sampled_frames"]]
    assert capture.released is True
    assert result["sample_count"] == 10
    assert timestamps[0] == 0.0
    assert timestamps[-1] >= 85.0
    assert result["sample_fps_target"] == 2.0
    assert abs(result["sample_fps_effective"] - 0.1) < 1e-9
