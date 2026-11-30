from __future__ import annotations

import pytest

from shorts_intelligence.fe_v4.ledger import StageLedger
from shorts_intelligence.fe_v4.ocr_tracks import classify_safe_zone,collapse_ocr_tracks
from shorts_intelligence.fe_v4.physics import compile_events,cut_beat_sync,semantic_overlap
from shorts_intelligence.fe_v4.router import route_archetype


def test_router_probabilities_sum_to_one():
    result=route_archetype(speech_ratio=.4,music_ratio=.8,speech_music_overlap=.6,
        cut_rate_per_min=24,text_area_ratio=.05,person_ratio=.7,motion_variance=.6)
    assert abs(sum(result.probabilities.values())-1)<1e-6
    assert result.primary in result.probabilities


def test_cut_beat_sync_and_unavailable():
    assert cut_beat_sync([1,2],[1.02,2.01])["f1"]==1.0
    assert cut_beat_sync([],[])["status"]=="unavailable"


def test_semantic_overlap_requires_both_modalities():
    assert semantic_overlap("","hello")["status"]=="unavailable"
    assert semantic_overlap("save this video","save this reel")["jaccard"]>0


def test_event_bounds_and_duplicate_ids_are_strict():
    with pytest.raises(ValueError):
        compile_events([{"event_id":"x","start_ms":0,"end_ms":1100,"confidence":1}],1000)
    with pytest.raises(ValueError):
        compile_events([{"event_id":"x","start_ms":0,"end_ms":1,"confidence":.5},
                        {"event_id":"x","start_ms":2,"end_ms":3,"confidence":.5}],100)


def test_ocr_temporal_track_collapse():
    rows=[{"timestamp_ms":0,"text":"SAVE THIS","confidence":.9,"bbox_norm":(.1,.2,.7,.3)},
          {"timestamp_ms":300,"text":"SAVE TH1S","confidence":.8,"bbox_norm":(.1,.2,.7,.3)}]
    tracks=collapse_ocr_tracks(rows,"instagram")
    assert len(tracks)==1 and tracks[0].observation_count==2
    assert classify_safe_zone((.1,.2,.7,.3),"instagram")[0]=="hook_top_safe"


def test_sqlite_ledger_reuses_only_successful_existing_artifact(tmp_path):
    artifact=tmp_path/"out.json"; artifact.write_text("{}")
    ledger=StageLedger(tmp_path/"state.sqlite3")
    key=ledger.start("a"*64,"test","1",{"x":1})
    assert ledger.reusable("a"*64,"test","1",{"x":1}) is None
    ledger.finish(key,"complete",str(artifact))
    assert ledger.reusable("a"*64,"test","1",{"x":1})==str(artifact)
    assert ledger.reusable("a"*64,"test","1",{"x":2}) is None
