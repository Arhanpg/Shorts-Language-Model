"""Stable contracts for ShortsLM Feature Engine v4."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

StageStatus = Literal["complete", "partial", "skipped", "failed", "unavailable"]
Archetype = Literal["talking_head", "motivational_edit", "dance_music", "visual_montage", "text_meme", "mixed", "unknown"]


@dataclass(slots=True)
class ModalityStatus:
    status: StageStatus
    engine: str
    detail: str | None = None
    model_revision: str | None = None
    device: str | None = None
    elapsed_ms: float | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class FeatureValue:
    value: float | int | str | bool | None
    confidence: float | None
    unit: str | None = None
    evidence_event_ids: list[str] = field(default_factory=list)
    note: str | None = None


@dataclass(slots=True)
class Event:
    event_id: str
    modality: str
    event_type: str
    start_ms: int
    end_ms: int
    confidence: float
    payload: dict[str, Any] = field(default_factory=dict)
    extractor: str = "shortslm-fe-v4"
    extractor_revision: str = "4.1.0"


@dataclass(slots=True)
class RouteDecision:
    probabilities: dict[str, float]
    primary: str
    activated_lanes: list[str]
    gated_lanes: list[str]
    reasons: list[str]


@dataclass(slots=True)
class ClipFeaturesV4:
    schema_version: str
    media: dict[str, Any]
    provenance: dict[str, Any]
    rights: dict[str, Any]
    route: RouteDecision
    modalities: dict[str, ModalityStatus]
    features: dict[str, FeatureValue]
    events: list[Event]
    quality: dict[str, Any]
    training_readiness: str = "NOT_READY"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
