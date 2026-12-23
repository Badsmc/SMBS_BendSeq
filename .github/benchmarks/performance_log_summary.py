"""Summarize locally recorded BendSeq performance without exposing CAD paths."""
import argparse
import json
from pathlib import Path
from statistics import median


def summarize(path):
    events=json.loads(Path(path).read_text(encoding="utf-8-sig"))["events"]
    frames=[]
    windows=[]
    for event in events:
        # Keep only numeric performance counters; no document names, geometry
        # coordinates, user paths, tool IDs or profile names.
        v=event.get("data",{})
        if event.get("event")=="COIN3D_FRAME" and isinstance(v.get("render_ms"),(int,float)):
            frames.append(v)
        if event.get("event")=="COIN3D_PERFORMANCE_WINDOW":
            windows.append(v)
    out={"legacy_frames":len(frames),"performance_windows":len(windows)}
    if frames:
        samples=[row["render_ms"] for row in frames]
        out["legacy_render_ms"]={"median":round(median(samples),3),"max":max(samples)}
    if windows:
        for field in ("rendered_fps","freecad_cpu_core_equivalents","rss_bytes","faces_mean"):
            values=[r[field] for r in windows if isinstance(r.get(field),(int,float))]
            if values:
                out[field]={"median":round(median(values),3),"maximum":max(values)}
        values=[r["render_submission_ms"]["p95"] for r in windows
                if isinstance(r.get("render_submission_ms"),dict)
                and isinstance(r["render_submission_ms"].get("p95"),(int,float))]
        if values:
            out["window_p95_render_submission_ms"]={"median":round(median(values),3),"maximum":max(values)}
    out["gpu_utilization"]="Not directly recorded; use OS GPU performance counters."
    return out


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log",type=Path)
    args=parser.parse_args()
    print(json.dumps(summarize(args.log),indent=2))
