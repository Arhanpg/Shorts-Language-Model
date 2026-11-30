"""Tier A Parquet and Tier B compact SFDL serialization."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def write_parquet(
    rows: list[dict[str, Any]],
    path: Path | str,
) -> dict[str, Any]:
    try:
        import pyarrow as arrow
        import pyarrow.parquet as parquet
    except ImportError as exc:
        raise RuntimeError(
            "Install the fe-v4 extra (pyarrow) to write Tier A Parquet."
        ) from exc

    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    schema = arrow.schema([
        ("media_sha256", arrow.string()),
        ("stage_key", arrow.string()),
        ("timestamp_ms", arrow.int64()),
        ("feature_name", arrow.string()),
        ("value", arrow.float64()),
        ("confidence", arrow.float32()),
        ("extractor_id", arrow.string()),
        ("extractor_revision", arrow.string()),
    ])
    table = arrow.Table.from_pylist(rows, schema=schema)
    parquet.write_table(
        table,
        output_path,
        compression="zstd",
        use_dictionary=True,
    )
    return {
        "rows": len(rows),
        "bytes": output_path.stat().st_size,
        "format": "parquet",
        "compression": "zstd",
    }


def compile_sfdl(record: dict[str, Any], max_events: int = 24) -> str:
    media = record.get("media", {})
    route = record.get("route", {})
    lines = [
        (
            f"CLIP {media.get('platform', 'unknown')}:"
            f"{media.get('media_id', 'unknown')} | "
            f"{media.get('duration_ms', 0) / 1000:.2f}s"
        ),
        (
            f"archetype: {route.get('primary', 'unknown')} "
            + " ".join(
                f"{key}={value:.2f}"
                for key, value in route.get("probabilities", {}).items()
            )
        ),
    ]

    for key, feature in sorted(record.get("features", {}).items()):
        if not isinstance(feature, dict) or feature.get("value") is None:
            continue
        value = feature["value"]
        if isinstance(value, float):
            value = round(value, 3)
        unit = f" ({feature.get('unit')})" if feature.get("unit") else ""
        lines.append(f"{key}: {value}{unit}")

    events = sorted(
        record.get("events", []),
        key=lambda item: (item["start_ms"], item["end_ms"]),
    )
    if len(events) > max_events and max_events > 1:
        indices = {
            round(index * (len(events) - 1) / (max_events - 1))
            for index in range(max_events)
        }
        events = [events[index] for index in sorted(indices)]
    else:
        events = events[:max_events]

    lines.append(
        f"events[{len(events)}] (start-end ms | modality:type | confidence | payload):"
    )
    for event in events:
        payload = json.dumps(
            event.get("payload", {}),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(payload) > 260:
            payload = payload[:257] + "..."
        lines.append(
            f"{event['start_ms']}-{event['end_ms']} | "
            f"{event['modality']}:{event['event_type']} | "
            f"{event.get('confidence', 0):.2f} | {payload}"
        )

    lines.append(
        f"training_readiness: {record.get('training_readiness', 'NOT_READY')}"
    )
    return "\n".join(lines)


def write_tier_b(
    record: dict[str, Any],
    path: Path | str,
) -> dict[str, Any]:
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    prompt = compile_sfdl(record)
    payload = {
        "schema_version": "SFDL-v4",
        "media_sha256": record.get("media", {}).get("sha256"),
        "prompt": prompt,
    }
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    return {
        "bytes": output_path.stat().st_size,
        "prompt_chars": len(prompt),
        "format": "sfdl-v4-json",
    }
