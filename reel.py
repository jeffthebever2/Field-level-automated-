#!/usr/bin/env python3
"""Local volleyball highlight suggestions and reviewed MP4 exports."""
import argparse
import json
import math
from pathlib import Path
import re
import statistics
import subprocess
import tempfile

FPS = 4
W, H = 96, 54
MAX_REEL = 175
MAX_BYTES = 590_000_000
LABELS = ("Kill", "Block", "Set / Assist", "Serve", "Dig", "Other")

def run(args):
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip()[-1800:] or "Video processing failed.")
    return result.stdout

def probe(path):
    data = json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]))
    if not any(s["codec_type"] == "video" for s in data["streams"]):
        raise ValueError("Source has no video stream.")
    length = float(data["format"]["duration"])
    if not math.isfinite(length) or length <= 0:
        raise ValueError("Source duration is invalid.")
    return length, any(s["codec_type"] == "audio" for s in data["streams"])

def motion(path, bounds):
    x1,y1,x2,y2 = bounds
    indexes = [y*W+x for y in range(int(y1*H), max(int(y1*H)+1,int(y2*H)))
               for x in range(int(x1*W), max(int(x1*W)+1,int(x2*W)))]
    size = W*H
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(["ffmpeg","-nostdin","-hide_banner","-loglevel","error",
                                 "-threads","2","-i",str(path),"-an","-sn","-dn",
                                 "-filter_threads","1","-vf",f"fps={FPS},scale={W}:{H},format=gray",
                                 "-f","rawvideo","-pix_fmt","gray","-"],stdout=subprocess.PIPE,stderr=errors)
        scores, prev = [], None
        with proc.stdout:
            while frame := proc.stdout.read(size):
                if len(frame) != size:
                    break
                if prev:
                    scores.append(sum(min(abs(frame[i]-prev[i]),40) for i in indexes)/len(indexes))
                else:
                    scores.append(0)
                prev = frame
        if proc.wait():
            errors.seek(0)
            raise ValueError(errors.read().decode(errors="replace")[-1800:] or "Could not decode source.")
    return scores

def propose(scores, duration, max_clips):
    if len(scores) < FPS*3:
        return []
    smooth = [sum(scores[max(0,i-4):i+5])/len(scores[max(0,i-4):i+5]) for i in range(len(scores))]
    baseline = statistics.median(smooth)
    mad = statistics.median(abs(v-baseline) for v in smooth)
    threshold = max(.25, baseline + max(.12, 1.35*mad))
    selected = []
    for i in sorted(range(len(smooth)), key=lambda j:(-smooth[j],j)):
        if smooth[i] < threshold or len(selected) == max_clips:
            break
        t = i/FPS
        start, end = max(0,t-8), min(duration,t+5)
        if end-start < 3 or any(start < c["end"]+1 and end > c["start"]-1 for c in selected):
            continue
        selected.append({"start":round(start,2),"end":round(end,2),"peak":round(t,2),
                         "label":"Other","note":"","approved":False})
    return sorted(selected,key=lambda c:c["start"])

def bounds_type(s):
    try:
        a,b,c,d = map(float,s.split(","))
        if not (0 <= a < c <= 1 and 0 <= b < d <= 1):
            raise ValueError()
    except ValueError:
        raise argparse.ArgumentTypeError("Use x1,y1,x2,y2 in normalized coordinates 0–1.") from None
    return a,b,c,d

def detect(args, source):
    duration,_ = probe(source)
    clips = propose(motion(source,args.roi),duration,args.max_clips)
    manifest = {"version":1,"source":{"name":source.name,"bytes":source.stat().st_size,"duration":duration},"clips":clips}
    directory = Path(args.out).resolve()
    directory.mkdir(parents=True,exist_ok=True)
    html = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    embedded = json.dumps(manifest,ensure_ascii=True).replace("<",r"\u003c")
    dest=directory/"review.html"
    with dest.open("x", encoding="utf-8") as f:
        f.write(html.replace("__EMBED_MANIFEST__",embedded))
    print(f"{len(clips)} motion candidates. Open {dest} and choose your original video.")

def approved_clips(manifest, source, duration):
    if manifest.get("version") != 1:
        raise ValueError("Unrecognized review file format.")
    src=manifest["source"]
    if src["name"]!=source.name or src["bytes"]!=source.stat().st_size or abs(src["duration"]-duration)>.1:
        raise ValueError("Choose the exact original video used for this review.")
    out=[]
    for c in manifest["clips"]:
        if c.get("approved") is not True:
            continue
        a,b=c["start"],c["end"]
        if type(a) not in (int,float) or type(b) not in (int,float) or not (0<=a<b<=duration+.005 and 1<=b-a<=45):
            raise ValueError("Approved ranges must be 1–45 seconds and within the source.")
        label=c.get("label")
        if label not in LABELS:
            raise ValueError("Unsupported play label.")
        out.append((a,b,label," ".join(str(c.get("note","")).split())[:240]))
    if not out:
        raise ValueError("Approve at least one clip in the review page.")
    ordered=sorted(out)
    if any(a < prev[1]-.01 for prev,(a,*_) in zip(ordered,ordered[1:])):
        raise ValueError("Approved clips overlap. Trim or remove one in the review page.")
    if sum(b-a for a,b,_,_ in out)>MAX_REEL:
        raise ValueError(f"Keep the approved reel at or below {MAX_REEL} seconds.")
    return out

def export(args, source):
    duration,audio = probe(source)
    manifest=json.loads(Path(args.review).read_text(encoding="utf-8"))
    clips=approved_clips(manifest,source,duration)
    out=Path(args.out).resolve()
    if out.suffix.lower()!=".mp4":
        raise ValueError("Output filename must end in .mp4.")
    notes=out.with_suffix(".txt")
    if out.exists() or notes.exists():
        raise ValueError("Output exists. Choose a new filename.")
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent,prefix=".reel-") as folder:
        tmp=Path(folder)
        for i,(a,b,_,_) in enumerate(clips):
            segment=tmp/f"{i:03}.mp4"
            cmd=["ffmpeg","-nostdin","-v","error","-threads","2","-ss",str(a),"-i",str(source),
                 "-t",str(b-a),"-map","0:v:0","-map_metadata","-1","-map_chapters","-1","-sn","-dn",
                 "-vf","scale=1920:1080:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30",
                 "-filter_threads","1","-c:v","libx264","-threads","2","-preset","veryfast",
                 "-pix_fmt","yuv420p","-crf","21","-maxrate","6500k","-bufsize","13000k"]
            cmd+=["-map","0:a:0","-c:a","aac","-ar","48000","-ac","2","-b:a","128k"] if audio and args.keep_audio else ["-an"]
            run(cmd+[str(segment)])
        concat=tmp/"concat.txt"
        concat.write_text("".join(f"file '{i:03}.mp4'\n" for i in range(len(clips))),encoding="utf-8")
        staged=tmp/"reel.mp4"
        run(["ffmpeg","-nostdin","-v","error","-f","concat","-safe","1","-i",str(concat),"-c","copy",
             "-map_metadata","-1","-map_chapters","-1","-movflags","+faststart",str(staged)])
        final_duration,_=probe(staged)
        if final_duration>180 or staged.stat().st_size>MAX_BYTES:
            raise ValueError("Finished reel exceeds FieldLevel limits.")
        staged.replace(out)
    with notes.open("x",encoding="utf-8") as f:
        f.write("Category: Highlights\n\nSuggested title: Volleyball recruiting highlights\n\n"
                "Source timestamps (review order):\n")
        for a,b,label,note in clips:
            f.write(f"{a:.2f}s–{b:.2f}s | {label}"+(f" | {note}" if note else "")+"\n")
    print(f"Exported {out} ({final_duration:.1f}s). Nothing was uploaded. Notes: {notes}")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    d=sub.add_parser("detect"); d.add_argument("video"); d.add_argument("--out",default="review-output")
    d.add_argument("--max-clips",type=int,choices=range(1,61),default=18,metavar="1–60")
    d.add_argument("--roi",type=bounds_type,default=(.12,.18,.88,.94),help="Normalized x1,y1,x2,y2 court crop.")
    e=sub.add_parser("export");e.add_argument("video");e.add_argument("--review",required=True)
    e.add_argument("--out",default="fieldlevel-reel.mp4");e.add_argument("--keep-audio",action="store_true")
    args=p.parse_args()
    try:
        source=Path(args.video).resolve(strict=True)
        if not source.is_file():
            raise ValueError("Choose a local video file.")
        (detect if args.command=="detect" else export)(args,source)
    except (OSError, ValueError, KeyError, TypeError) as err:
        p.exit(2,f"Error: {err}\n")

if __name__=="__main__":
    main()
