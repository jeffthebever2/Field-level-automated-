"""Queue authorized public YouTube match URLs for the private reel review tool."""
import argparse
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit

VID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
ATTEMPTS = 10
LOCK_SECONDS = 8400
MAX_SECONDS = 4 * 3600


def video_id(url):
    p = urlsplit(url)
    parts = p.path.strip("/").split("/")
    if p.scheme != "https" or p.netloc not in {
        "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"
    }:
        raise ValueError("Use a direct HTTPS YouTube match link.")
    if p.netloc == "youtu.be" and len(parts) == 1:
        value = parts[0]
    elif parts == ["watch"]:
        v = parse_qs(p.query).get("v", [])
        value = v[0] if len(v) == 1 else ""
    elif len(parts) == 2 and parts[0] == "live":
        value = parts[1]
    else:
        value = ""
    if not VID.fullmatch(value):
        raise ValueError("Use a direct YouTube watch, live replay, or youtu.be link.")
    return value


def open_queue(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(root / "jobs.db", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id TEXT PRIMARY KEY, state TEXT NOT NULL, tries INTEGER NOT NULL,
        due REAL NOT NULL, detail TEXT NOT NULL)""")
    return db


def add(db, vid):
    with db:
        db.execute("INSERT OR IGNORE INTO jobs VALUES (?, 'queued', 0, 0, '')", (vid,))


def claim(db, now):
    db.execute("BEGIN IMMEDIATE")
    with db:
        db.execute("""UPDATE jobs SET state='failed', detail='Retry limit reached.'
                      WHERE state='running' AND due<=? AND tries>=?""", (now, ATTEMPTS))
        row = db.execute("""SELECT id, tries FROM jobs
            WHERE state IN ('queued','waiting','running') AND due<=? AND tries<?
            ORDER BY due, id LIMIT 1""", (now, ATTEMPTS)).fetchone()
        if row:
            attempt = row["tries"] + 1
            db.execute("UPDATE jobs SET state='running', tries=?, due=? WHERE id=?",
                       (attempt, now + LOCK_SECONDS, row["id"]))
            return row["id"], attempt
    return None


class Issue(Exception):
    def __init__(self, description, retryable=True):
        super().__init__(description)
        self.retryable = retryable


def run(cmd, timeout=120):
    try:
        return subprocess.run(cmd, text=True, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise Issue("A processing step timed out.") from None
    except FileNotFoundError:
        raise Issue("A required executable is missing.", False) from None


def fetch_error(stderr):
    text = stderr.lower()
    if any(w in text for w in ("confirm you", "sign in", "private video",
                               "members-only", "not available in your country")):
        return Issue("YouTube requires access this downloader does not have.", False)
    if "video unavailable" in text or "removed by" in text:
        return Issue("YouTube says this video is unavailable.", False)
    if "403" in text or "429" in text:
        return Issue("YouTube refused the media request. No video saved.")
    return Issue("Could not obtain complete media from YouTube.")


def verify_file(path, expected):
    r = run(["ffprobe","-v","error","-show_entries","stream=codec_type:format=duration",
             "-of","json",str(path)])
    try:
        info = json.loads(r.stdout)
        duration = float(info["format"]["duration"])
        types = {s.get("codec_type") for s in info["streams"]}
    except (ValueError, KeyError, TypeError):
        raise Issue("Downloaded file was empty or unreadable.") from None
    if r.returncode or "video" not in types or not math.isfinite(duration) or duration < 1:
        raise Issue("Downloaded file does not contain usable video.")
    if abs(expected-duration) > max(6, expected*.025):
        raise Issue("Downloaded video is incomplete or does not match the expected duration.")
    for point in (0, max(0, duration-3)):
        dec = run(["ffmpeg","-v","error","-xerror","-ss",str(point),"-i",str(path),
                   "-map","0:v:0","-frames:v","1","-f","framehash","-"])
        if dec.returncode or not any(s and not s.startswith("#") for s in dec.stdout.splitlines()):
            raise Issue("Downloaded video failed a frame decode check.")


def youtube_runtime_flags():
    # yt-dlp enables Deno by default, but Node needs explicit opt-in.
    # Use only an already-installed local runtime; do not fetch plugins.
    if not shutil.which("deno") and shutil.which("node"):
        return ["--js-runtimes", "node"]
    return []


def process(root, vid, ytdlp):
    base = root / vid
    stage = base / "pending"
    out = base / "result"
    clipper = Path(__file__).with_name("reel.py")
    base.mkdir(mode=0o700, exist_ok=True)
    if (out/"match.mp4").is_file() and (out/"review"/"review.html").is_file():
        return "Recovered an already-completed private review."
    if out.exists():
        raise Issue("An existing result was preserved; refusing to overwrite it.", False)
    # All scratch files are private; no transfer outside this queue.
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(mode=0o700)
    common = [ytdlp, "--ignore-config", "--no-playlist", "--socket-timeout", "20",
              "--retries", "1", "--fragment-retries", "2"] + youtube_runtime_flags()
    url = "https://www.youtube.com/watch?v=" + vid
    r = run(common+["--dump-single-json", "--skip-download", "--", url])
    if r.returncode:
        raise fetch_error(r.stderr)
    try:
        meta = json.loads(r.stdout)
    except ValueError:
        raise Issue("YouTube metadata could not be read.") from None
    if meta.get("live_status") in {"is_live", "is_upcoming", "post_live"}:
        raise Issue("Replay is not yet an archived video.")
    if meta.get("id") != vid:
        raise Issue("The downloaded metadata did not match the queued video.", False)
    duration = meta.get("duration")
    if not isinstance(duration, (int,float)) or not math.isfinite(duration) or not 1 <= duration <= MAX_SECONDS:
        raise Issue("No valid match duration within the four-hour limit.", False)
    r = run(common+["--no-progress", "--max-filesize","1800M", "--abort-on-unavailable-fragments",
                    "-f","bv[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/bv[height<=720][ext=mp4]",
                    "--merge-output-format","mp4","-o",str(stage/"match.%(ext)s"),"--",url],
            timeout=3800)
    if r.returncode:
        raise fetch_error(r.stderr)
    video = stage/"match.mp4"
    if not video.is_file():
        raise Issue("Download finished without producing an MP4.")
    verify_file(video,duration)
    review = stage/"review"
    result = run([sys.executable,str(clipper),"detect",str(video),"--out",str(review)], timeout=3800)
    if result.returncode or not (review/"review.html").is_file():
        raise Issue("Match downloaded, but review generation failed.")
    # Keep the basename unchanged: the review plan binds to it and its exact bytes.
    os.replace(stage,out)
    return "Verified match.mp4 and prepared private review/review.html."


def one(db, root, ytdlp, now=None):
    work = claim(db,time.time() if now is None else now)
    if not work:
        return False
    vid, tries = work
    try:
        detail = process(root,vid,ytdlp)
        state, due = "ready", 0
    except Issue as exc:
        retry = exc.retryable and tries < ATTEMPTS
        state = "waiting" if retry else "failed"
        due = (time.time() if now is None else now) + min(4*3600, 600*2**(tries-1)) if retry else 0
        detail = str(exc)
        if not retry and exc.retryable:
            detail += " Retry limit reached."
        pending = root/vid/"pending"
        if pending.is_dir():
            shutil.rmtree(pending)
    except OSError:
        state, due, detail = "failed", 0, "Local storage refused an operation; no completed review was recorded."
    with db:
        db.execute("UPDATE jobs SET state=?,due=?,detail=? WHERE id=? AND tries=?",
                   (state,due,detail,vid,tries))
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path.home()/".fieldlevel-intake")
    subs = parser.add_subparsers(dest="command",required=True)
    enqueue = subs.add_parser("add")
    enqueue.add_argument("urls",nargs="+")
    enqueue.add_argument("--authorized", action="store_true", required=True,
                         help="Confirm you own or have permission to download and clip these recordings.")
    worker = subs.add_parser("worker")
    worker.add_argument("--watch",action="store_true",help="Wait for new jobs and retries.")
    worker.add_argument("--yt-dlp",default="yt-dlp")
    subs.add_parser("status")
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    with closing(open_queue(root)) as db:
        if args.command == "add":
            try:
                ids = [video_id(url) for url in args.urls]
            except ValueError as exc:
                parser.error(str(exc))
            for vid in ids:
                add(db,vid)
                print(vid,"queued (or already present)")
        elif args.command == "worker":
            for executable in (args.yt_dlp,"ffmpeg","ffprobe"):
                if not shutil.which(executable):
                    parser.error(f"Missing executable: {executable}")
            while True:
                if not one(db,root,args.yt_dlp):
                    if not args.watch:
                        break
                    time.sleep(30)
        else:
            for r in db.execute("SELECT * FROM jobs ORDER BY id"):
                retry = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(r["due"])) if r["state"]=="waiting" else ""
                destination = str(root/r["id"]/"result"/"review"/"review.html") if r["state"]=="ready" else ""
                print(r["id"],r["state"],f'attempts={r["tries"]}',r["detail"],retry,destination)


if __name__ == "__main__":
    main()
