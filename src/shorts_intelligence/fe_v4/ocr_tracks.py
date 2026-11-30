"""OCR observation collapsing and 9:16 platform safe-zone geometry."""
from __future__ import annotations

from dataclasses import dataclass,field
from difflib import SequenceMatcher
from statistics import median

SAFE_ZONES={
 "instagram":{"x_min":40/1080,"x_max":(1080-162)/1080,"y_min":173/1920,"y_max":(1920-576)/1920},
 "youtube":{"x_min":40/1080,"x_max":(1080-178)/1080,"y_min":144/1920,"y_max":(1920-470)/1920},
}


def classify_safe_zone(box: tuple[float,float,float,float],platform: str)->tuple[str,bool]:
    if platform not in SAFE_ZONES:
        return "unknown_platform",False
    x1,y1,x2,y2=box; z=SAFE_ZONES[platform]
    if y1<z["y_min"]: return "top_ui_occluded",True
    if y2>z["y_max"]: return "bottom_caption_occluded",True
    if x1<z["x_min"] or x2>z["x_max"]: return "side_ui_occluded",True
    cy=(y1+y2)/2
    return ("hook_top_safe" if cy<.35 else "center_safe" if cy<.62 else "lower_sub_safe"),False


def _iou(a,b):
    x1,y1=max(a[0],b[0]),max(a[1],b[1]); x2,y2=min(a[2],b[2]),min(a[3],b[3])
    inter=max(0,x2-x1)*max(0,y2-y1)
    aa=max(1e-9,(a[2]-a[0])*(a[3]-a[1])); bb=max(1e-9,(b[2]-b[0])*(b[3]-b[1]))
    return inter/(aa+bb-inter)


@dataclass(slots=True)
class OCRTrack:
    track_id:str
    start_ms:int
    end_ms:int
    text:str
    mean_confidence:float
    bbox_norm:tuple[float,float,float,float]
    observation_count:int
    zone_tag:str
    ui_occluded:bool
    readings:list[tuple[str,float]]=field(default_factory=list,repr=False)


def collapse_ocr_tracks(observations:list[dict],platform:str,max_gap_ms:int=750,
                        iou_threshold:float=.45,text_similarity:float=.78)->list[OCRTrack]:
    active=[]; finished=[]; next_id=0
    for obs in sorted(observations,key=lambda x:int(x["timestamp_ms"])):
        text=" ".join(str(obs.get("text","")).split()); conf=float(obs.get("confidence",0))
        box=tuple(float(v) for v in obs.get("bbox_norm",(0,0,0,0)))
        if not text or len(box)!=4 or conf<.35: continue
        match=None
        for track in active:
            if int(obs["timestamp_ms"])-track["end_ms"]>max_gap_ms: continue
            sim=SequenceMatcher(None,text.casefold(),track["text"].casefold()).ratio()
            old=track["boxes"][-1]
            centroid=abs((box[1]+box[3]-old[1]-old[3])/2)
            if (_iou(box,old)>=iou_threshold and sim>=.60) or (sim>=text_similarity and centroid<.08):
                match=track; break
        if match is None:
            active.append({"id":next_id,"start_ms":int(obs["timestamp_ms"]),"end_ms":int(obs["timestamp_ms"]),
                           "text":text,"readings":[(text,conf)],"boxes":[box]})
            next_id+=1
        else:
            match["end_ms"]=int(obs["timestamp_ms"]); match["readings"].append((text,conf))
            match["boxes"].append(box); match["text"]=max(match["readings"],key=lambda x:x[1])[0]
        now=int(obs["timestamp_ms"]); still=[]
        for track in active:
            (finished if now-track["end_ms"]>max_gap_ms else still).append(track)
        active=still
    result=[]
    for track in finished+active:
        boxes=track["boxes"]
        box=tuple(float(median([b[i] for b in boxes])) for i in range(4))
        confidence=sum(c for _,c in track["readings"])/len(track["readings"])
        zone,occluded=classify_safe_zone(box,platform)
        result.append(OCRTrack(f"ocr_{track['id']:05d}",track["start_ms"],track["end_ms"],
            track["text"],confidence,box,len(boxes),zone,occluded,track["readings"]))
    return sorted(result,key=lambda x:x.start_ms)
