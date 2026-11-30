"""Tier A Parquet and Tier B compact SFDL serialization."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def write_parquet(rows:list[dict[str,Any]],path:Path|str)->dict[str,Any]:
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise RuntimeError("Install the fe-v4 extra (pyarrow) to write Tier A Parquet.") from exc
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    schema=pa.schema([("media_sha256",pa.string()),("stage_key",pa.string()),
        ("timestamp_ms",pa.int64()),("feature_name",pa.string()),("value",pa.float64()),
        ("confidence",pa.float32()),("extractor_id",pa.string()),("extractor_revision",pa.string())])
    table=pa.Table.from_pylist(rows,schema=schema)
    pq.write_table(table,path,compression="zstd",use_dictionary=True)
    return {"rows":len(rows),"bytes":path.stat().st_size,"format":"parquet","compression":"zstd"}


def compile_sfdl(record:dict[str,Any],max_events:int=24)->str:
    media=record.get("media",{}); route=record.get("route",{})
    lines=[f"CLIP {media.get('platform','unknown')}:{media.get('media_id','unknown')} | {media.get('duration_ms',0)/1000:.2f}s",
           f"archetype: {route.get('primary','unknown')} "+" ".join(f"{k}={v:.2f}" for k,v in route.get("probabilities",{}).items())]
    for key,item in sorted(record.get("features",{}).items()):
        if isinstance(item,dict) and item.get("value") is not None:
            value=item["value"]; value=round(value,3) if isinstance(value,float) else value
            lines.append(f"{key}: {value}"+(f" ({item.get('unit')})" if item.get("unit") else ""))
    events=sorted(record.get("events",[]),key=lambda x:(x["start_ms"],x["end_ms"]))[:max_events]
    lines.append(f"events[{len(events)}] (start-end ms | modality:type | confidence | payload):")
    for event in events:
        payload=json.dumps(event.get("payload",{}),ensure_ascii=False,separators=(",",":"))
        if len(payload)>260: payload=payload[:257]+"..."
        lines.append(f"{event['start_ms']}-{event['end_ms']} | {event['modality']}:{event['event_type']} | {event.get('confidence',0):.2f} | {payload}")
    lines.append(f"training_readiness: {record.get('training_readiness','NOT_READY')}")
    return "\n".join(lines)


def write_tier_b(record:dict[str,Any],path:Path|str)->dict[str,Any]:
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    prompt=compile_sfdl(record)
    payload={"schema_version":"SFDL-v4","media_sha256":record.get("media",{}).get("sha256"),"prompt":prompt,"record":record}
    path.write_text(json.dumps(payload,ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf-8")
    return {"bytes":path.stat().st_size,"prompt_chars":len(prompt),"format":"sfdl-v4-json"}
