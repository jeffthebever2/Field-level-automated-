"""Create local short review clips so playback never seeks across the full match."""
import argparse
import html
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

from reel import probe

PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; media-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Volleyball clip playback</title>
<style>
*{box-sizing:border-box} body{margin:0;background:#15191c;color:#f2f6f5;font:16px/1.5 system-ui}
main{margin:auto;padding:20px;max-width:1080px} h1,h2{line-height:1.2} video{display:block;background:black;
max-height:65vh;width:100%;aspect-ratio:16/9} output{display:block;margin:12px 0} .clips{display:flex;flex-wrap:wrap;gap:8px}
button{color:#eaf9f2;background:#232d2b;border:1px solid #667d75;border-radius:7px;padding:7px 10px;font:inherit;cursor:pointer}
button[aria-pressed=true]{background:#b6f1da;color:#132723} button:focus-visible{outline:3px solid #ffde90}
</style>
<main><h1>Volleyball clip playback</h1>
<p>Watch these short files without seeking through the full match. They’re motion candidates, not confirmed highlights.</p>
<video id="player" controls playsinline preload="metadata" src="clip-01.mp4"></video>
<output id="status" aria-live="polite">Clip 1 · __FIRST__</output>
<div class="clips" aria-label="Candidate clips">__BUTTONS__</div>
</main>
<script>
"use strict";
const player=document.getElementById("player");
const status=document.getElementById("status");
const clips=[...document.querySelectorAll("button[data-clip]")];
let current=clips[0],serial=0;
for(const button of clips) button.onclick=()=>{
 if(button===current){player.play().catch(()=>{});return;}
 ++serial;
 current.setAttribute("aria-pressed","false");
 current=button;
 current.setAttribute("aria-pressed","true");
 status.textContent=button.textContent;
 player.src=button.dataset.clip;
 const token=serial;
 player.play().catch(error=>{
  if(token===serial&&error.name!=="AbortError")
   status.textContent=button.textContent+" · Press Play to start.";
 });
};
player.addEventListener("error",()=>{status.textContent=current.textContent+" · This local clip could not open in the browser.";});
</script></html>
"""


def read_clips(review, source):
    match = re.search(r'<script id="manifest" type="application/json">(.*?)</script>',
                      review.read_text(encoding="utf-8"), re.S)
    if not match:
        raise ValueError("Choose a generated volleyball review HTML file.")
    m = json.loads(match[1])
    d, _ = probe(source)
    if m["version"] != 1 or m["source"]["name"] != source.name or \
       m["source"]["bytes"] != source.stat().st_size or abs(m["source"]["duration"] - d) > .1:
        raise ValueError("This review does not match the original video.")
    clips = m["clips"]
    if not 1 <= len(clips) <= 60:
        raise ValueError("Playback supports between 1 and 60 candidate clips.")
    for c in clips:
        a, b = c["start"], c["end"]
        if type(a) not in (int, float) or type(b) not in (int, float) or \
           not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b <= d + .005 and 1 <= b-a <= 45):
            raise ValueError("Invalid candidate clip timing.")
    return clips


def stamp(t):
    return f"{int(t)//60}:{int(t)%60:02}"


def build(source, review, out):
    clips = read_clips(review, source)
    if out.exists():
        raise ValueError("Choose a new playback folder; the existing copy was preserved.")
    out.parent.mkdir(parents=True, exist_ok=True)
    markup = []
    with tempfile.TemporaryDirectory(prefix=".reel-playback-", dir=out.parent) as t:
        private = Path(t) / "playback"
        private.mkdir()
        for i, c in enumerate(clips, 1):
            a, b = c["start"], c["end"]
            name = f"clip-{i:02}.mp4"
            file = private / name
            subprocess.run([
                "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-ss", str(a), "-i", str(source),
                "-t", str(b-a), "-map", "0:v:0", "-map", "0:a:0?", "-vf",
                "scale=w='min(1280,iw)':h='min(720,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,fps=30",
                "-c:v", "libx264", "-threads", "3", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-g", "30", "-keyint_min", "30", "-sc_threshold", "0",
                "-c:a", "aac", "-b:a", "128k", "-map_metadata", "-1", "-map_chapters", "-1",
                "-movflags", "+faststart", str(file)], check=True, timeout=180)
            duration, _ = probe(file)
            if abs(duration - (b-a)) > .3:
                raise ValueError(f"Preview length did not match clip {i}.")
            title = f"Clip {i} · {stamp(a)}–{stamp(b)}"
            markup.append(f'<button type="button" data-clip="{name}" aria-pressed="{str(i==1).lower()}">{html.escape(title)}</button>')
        first = f"{stamp(clips[0]['start'])}–{stamp(clips[0]['end'])}"
        (private/"watch.html").write_text(PAGE.replace("__BUTTONS__", "\n".join(markup)).replace("__FIRST__", first),
                                         encoding="utf-8")
        private.rename(out)
    print(f"Prepared {len(clips)} local playback files: {out/'watch.html'}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("video", type=Path)
    p.add_argument("--review", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    try:
        build(a.video.resolve(), a.review.resolve(), a.out.resolve())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        p.exit(1, f"{exc}\n")

if __name__ == "__main__":
    main()
