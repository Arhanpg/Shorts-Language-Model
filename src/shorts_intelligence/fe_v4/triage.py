"""Low-cost media triage. Heuristic signals are named as proxies, not model outputs."""
from __future__ import annotations

import json,subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np


def _fraction(value:str|None)->float|None:
    if not value or value in {"0/0","N/A"}: return None
    try:
        a,b=value.split("/",1); return float(a)/float(b) if float(b) else None
    except Exception: return None


def ffprobe(path:Path|str)->dict[str,Any]:
    result=subprocess.run(["ffprobe","-v","error","-show_streams","-show_format","-of","json",str(path)],
                          capture_output=True,text=True,check=True,timeout=60)
    data=json.loads(result.stdout); streams=data.get("streams",[])
    video=next((x for x in streams if x.get("codec_type")=="video"),{})
    audio=next((x for x in streams if x.get("codec_type")=="audio"),{})
    fmt=data.get("format",{}); duration=float(video.get("duration") or fmt.get("duration") or 0)
    rotation=0
    for side in video.get("side_data_list",[]):
        if "rotation" in side: rotation=int(side["rotation"])%360
    return {"duration_s":duration,"duration_ms":int(round(duration*1000)),
            "width":int(video.get("width",0)),"height":int(video.get("height",0)),
            "codec":video.get("codec_name"),"fps":_fraction(video.get("avg_frame_rate")),
            "rotation":rotation,"audio_present":bool(audio),"audio_codec":audio.get("codec_name"),
            "format":fmt.get("format_name"),"bit_rate":int(fmt.get("bit_rate") or 0)}


def probe_visual(path:Path|str,duration_s:float,sample_fps:float=1.0,max_frames:int=48)->dict[str,Any]:
    cap=cv2.VideoCapture(str(path))
    if not cap.isOpened(): raise RuntimeError(f"OpenCV could not open video: {path}")
    fps=cap.get(cv2.CAP_PROP_FPS) or 30.0; frames=[]; previous=None; cuts=[]; edge_density=[]
    step=max(1,int(round(fps/max(sample_fps,.1)))); index=0
    while len(frames)<max_frames:
        ok,frame=cap.read()
        if not ok: break
        if index%step==0:
            h,w=frame.shape[:2]; small=cv2.resize(frame,(96,54))
            hsv=cv2.cvtColor(small,cv2.COLOR_BGR2HSV)
            hist=cv2.calcHist([hsv],[0,1],None,[16,16],[0,180,0,256])
            if previous is not None and cv2.compareHist(previous,hist,cv2.HISTCMP_BHATTACHARYYA)>.55:
                cuts.append(index/fps)
            previous=hist
            gray=cv2.cvtColor(small,cv2.COLOR_BGR2GRAY)
            edges=cv2.Canny(gray,70,150); density=float(np.mean(edges>0)); edge_density.append(density)
            frames.append({"timestamp_s":index/fps,"timestamp_ms":int(round(index/fps*1000)),
                           "width":w,"height":h,"edge_density_proxy":density})
        index+=1
    cap.release()
    return {"sample_count":len(frames),"sampled_frames":frames,"cut_times_s":cuts,
            "cut_rate_per_min":len(cuts)/max(duration_s/60,1e-6),
            "text_area_proxy":float(np.mean(edge_density)) if edge_density else None,
            "person_ratio":None,"motion_variance":None,
            "note":"Histogram cut candidates and edge-density proxy only; no learned shot/person/text detector ran."}


def probe_audio(path:Path|str)->dict[str,Any]:
    try: import av
    except ImportError: return {"status":"unavailable","rms_samples":[],"speech_ratio":None,"music_ratio":None}
    container=av.open(str(path)); stream=next((s for s in container.streams if s.type=="audio"),None)
    if stream is None: container.close(); return {"status":"skipped","rms_samples":[],"speech_ratio":None,"music_ratio":None}
    rate=stream.rate or 16000; rms=[]
    for frame in container.decode(stream):
        array=frame.to_ndarray().astype(np.float32).reshape(-1)
        if len(array):
            value=float(np.sqrt(np.mean(array*array)+1e-12))
            timestamp=float(frame.pts*stream.time_base) if frame.pts is not None else (rms[-1][0]+.1 if rms else 0)
            rms.append((round(timestamp,3),value))
    container.close()
    return {"status":"partial" if rms else "unavailable","rms_samples":rms,
            "speech_ratio":None,"music_ratio":None,"overlap_ratio":None,
            "note":"RMS envelope only; speech/music classification requires a validated acoustic classifier."}
