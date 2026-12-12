#!/usr/bin/env python3
"""Local volleyball highlight suggestions and reviewed MP4 exports."""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile

# --- Motion sampling -------------------------------------------------------
SAMPLE_FPS = 4                # frames analysed per second of video
THUMB_W, THUMB_H = 96, 54     # frames are shrunk to this grayscale size first
PIXEL_DELTA_CAP = 40          # clamp per-pixel change so a few hot pixels can't dominate
CUT_PIXEL_DELTA = 28          # a pixel changing this much counts toward "whole frame changed"
CUT_FRACTION = 0.65           # above this share of changed pixels, the frame is a cut or flash
DEFAULT_ROI = (0.12, 0.18, 0.88, 0.94)  # left, top, right, bottom as fractions of the frame

# --- Turning motion into suggested windows ---------------------------------
SMOOTH_RADIUS = 2             # median over 2 samples each side
FLOOR_PERCENTILE = 0.25       # "quiet" level of this match
UPPER_PERCENTILE = 0.90       # "busy" level of this match
MIN_SPREAD = 0.18             # avoid triggering on noise in very static footage
ONSET_LEVEL = 0.46            # share of the quiet-to-busy spread that counts as strong motion
RELEASE_LEVEL = 0.22          # share of the spread that still counts as the rally continuing
BRIDGE_SECONDS = 2            # pauses shorter than this stay inside one rally
MIN_STRONG_SECONDS = 1        # a rally needs at least this much strong motion
LEAD_IN_SECONDS = 4           # added before the first movement (the serve)
FOLLOW_THROUGH_SECONDS = 2    # added after the last movement
PEAK_LEAD_SECONDS = 18        # when a 34 s window is capped, keep up to this much before its peak
MIN_SUGGESTION_SECONDS = 3
CONFIDENCE_CAP_SECONDS = 15   # longer runs don't rank higher just for being long
DEFAULT_MAX_SUGGESTION_SECONDS = 34

# --- Reel limits -----------------------------------------------------------
# FieldLevel: "Your videos can be 3 minutes each, up to 600MB" (support article 811785).
FIELDLEVEL_MAX_SECONDS = 180
MAX_REEL_SECONDS = 175        # headroom under FieldLevel's 3 minutes
MAX_REEL_BYTES = 590_000_000  # headroom under FieldLevel's 600MB
MIN_CLIP_SECONDS = 1
MAX_CLIP_SECONDS = 45
LABELS = ("Kill", "Block", "Set / Assist", "Serve", "Dig", "Other")
NOTE_LIMIT = 240

REVIEW_VERSION = 1
FFMPEG_MISSING = "{tool} was not found. Install FFmpeg and make sure ffmpeg and ffprobe are on your PATH."


# --- Helpers ---------------------------------------------------------------
def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def to_seconds(value) -> float | None:
    """A finite, non-negative number of seconds, or None."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def run(args: list[str]) -> str:
    """Run an FFmpeg tool and return stdout, or raise ValueError with its error text."""
    try:
        result = subprocess.run(args, capture_output=True, text=True)
    except FileNotFoundError:
        raise ValueError(FFMPEG_MISSING.format(tool=args[0])) from None
    if result.returncode:
        raise ValueError(result.stderr.strip()[-1800:] or f"{args[0]} failed.")
    return result.stdout


def probe(path: Path) -> tuple[float, bool]:
    """Return (duration in seconds, has audio) for a video file."""
    output = run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)])
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        raise ValueError(f"Could not read {path.name} with ffprobe.") from None
    streams = data.get("streams") or []
    video = [s for s in streams if s.get("codec_type") == "video"]
    if not video:
        raise ValueError(f"{path.name} has no video stream.")
    duration = to_seconds((data.get("format") or {}).get("duration")) or to_seconds(video[0].get("duration"))
    if not duration:
        raise ValueError(f"Could not read the length of {path.name}. Re-save it as MP4 and try again.")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return duration, has_audio


def warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr)


# --- Detection -------------------------------------------------------------
def roi_pixels(roi: tuple[float, float, float, float]) -> list[int]:
    """Indexes of thumbnail pixels inside the court crop (at least one row and column)."""
    left, top, right, bottom = roi
    x0, y0 = int(left * THUMB_W), int(top * THUMB_H)
    x1, y1 = max(x0 + 1, int(right * THUMB_W)), max(y0 + 1, int(bottom * THUMB_H))
    return [y * THUMB_W + x for y in range(y0, y1) for x in range(x0, x1)]


def frame_score(frame: bytes, previous: bytes, pixels: list[int]) -> float:
    """Average clamped brightness change inside the crop; 0 for a cut or flash."""
    changes = [abs(frame[i] - previous[i]) for i in pixels]
    if sum(change >= CUT_PIXEL_DELTA for change in changes) / len(changes) > CUT_FRACTION:
        return 0.0
    return sum(min(change, PIXEL_DELTA_CAP) for change in changes) / len(changes)


def motion(path: Path, roi: tuple[float, float, float, float]) -> list[float]:
    """Score motion in the court crop for each sampled frame."""
    pixels = roi_pixels(roi)
    frame_size = THUMB_W * THUMB_H
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2",
           "-i", str(path), "-an", "-sn", "-dn", "-filter_threads", "1",
           "-vf", f"fps={SAMPLE_FPS},scale={THUMB_W}:{THUMB_H},format=gray",
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    scores: list[float] = []
    with tempfile.TemporaryFile() as errors:  # a file, so a chatty stderr can't block the pipe
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors)
        except FileNotFoundError:
            raise ValueError(FFMPEG_MISSING.format(tool="ffmpeg")) from None
        previous = None
        with proc.stdout:
            while (frame := proc.stdout.read(frame_size)) and len(frame) == frame_size:
                scores.append(frame_score(frame, previous, pixels) if previous else 0.0)
                previous = frame
        if proc.wait():
            errors.seek(0)
            message = errors.read().decode(errors="replace").strip()[-1800:]
            raise ValueError(message or f"Could not decode {path.name}.")
    return scores


def find_runs(smooth: list[float], onset: float, release: float) -> list[tuple[int, int]]:
    """Sample ranges that stay above `release`, bridging short pauses, with enough strong motion."""
    bridge = SAMPLE_FPS * BRIDGE_SECONDS
    runs, start, last, strong = [], None, None, 0
    for i, value in enumerate(smooth + [0.0] * bridge):  # trailing quiet closes a final run
        if value >= release:
            if start is None:
                start = i
            last = i
            strong += value >= onset
        elif start is not None and i - last >= bridge:
            if strong >= SAMPLE_FPS * MIN_STRONG_SECONDS:
                runs.append((start, last))
            start, last, strong = None, None, 0
    return runs


def propose(scores: list[float], duration: float, max_clips: int,
            max_seconds: float = DEFAULT_MAX_SUGGESTION_SECONDS) -> list[dict]:
    """Find sustained rises in motion, pad them toward quiet boundaries, and keep the best."""
    if len(scores) < SAMPLE_FPS * 3:
        return []
    smooth = [statistics.median(scores[max(0, i - SMOOTH_RADIUS):i + SMOOTH_RADIUS + 1])
              for i in range(len(scores))]
    ordered = sorted(smooth)
    floor = ordered[int(FLOOR_PERCENTILE * (len(ordered) - 1))]
    upper = ordered[int(UPPER_PERCENTILE * (len(ordered) - 1))]
    spread = max(upper - floor, MIN_SPREAD)
    runs = find_runs(smooth, floor + ONSET_LEVEL * spread, floor + RELEASE_LEVEL * spread)

    candidates = []
    for first, last in runs:
        peak = max(range(first, last + 1), key=lambda i: smooth[i])
        start = max(0.0, first / SAMPLE_FPS - LEAD_IN_SECONDS)
        end = min(duration, (last + 1) / SAMPLE_FPS + FOLLOW_THROUGH_SECONDS)
        if end - start > max_seconds:  # long stretch: keep a window around the busiest moment
            lead = PEAK_LEAD_SECONDS * max_seconds / DEFAULT_MAX_SUGGESTION_SECONDS  # 18 s of 34 by default
            start = max(start, peak / SAMPLE_FPS - lead)
            end = min(end, start + max_seconds)
        if end - start < MIN_SUGGESTION_SECONDS:
            continue
        confidence = min((last - first + 1) / SAMPLE_FPS, CONFIDENCE_CAP_SECONDS) * (smooth[peak] - floor)
        clip = dict(start=round(start, 2), end=round(end, 2), peak=round(peak / SAMPLE_FPS, 2),
                    label="Other", note="", approved=False)
        candidates.append((confidence, clip))

    selected: list[dict] = []
    for _, clip in sorted(candidates, key=lambda entry: (-entry[0], entry[1]["start"])):
        if not any(clip["start"] < kept["end"] and clip["end"] > kept["start"] for kept in selected):
            selected.append(clip)
        if len(selected) == max_clips:
            break
    return sorted(selected, key=lambda clip: clip["start"])


def detect(args, source: Path) -> None:
    duration, _ = probe(source)
    clips = propose(motion(source, args.roi), duration, args.max_clips, args.max_clip_seconds)
    manifest = {
        "version": REVIEW_VERSION,
        "source": {"name": source.name, "bytes": source.stat().st_size, "duration": duration},
        "limits": {"min_clip": MIN_CLIP_SECONDS, "max_clip": MAX_CLIP_SECONDS,
                   "max_reel": MAX_REEL_SECONDS, "labels": list(LABELS)},
        "clips": clips,
    }
    directory = Path(args.out).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    page = directory / "review.html"
    if page.exists():
        raise ValueError(f"{page} already exists. Use a new --out folder so an earlier review isn't lost.")
    template = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    embedded = json.dumps(manifest, ensure_ascii=True).replace("<", r"<")  # can't close the script tag
    with page.open("x", encoding="utf-8") as f:
        f.write(template.replace("__EMBED_MANIFEST__", embedded))
    if clips:
        print(f"{len(clips)} motion candidates. Open {page} and choose your original video.")
    else:
        print(f"No strong motion found. Open {page}, choose your original video and add clips by hand.")


# --- Benchmark -------------------------------------------------------------
def read_reference_rallies(path: str, duration: float) -> list[tuple[float, float]]:
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or not {"start", "end"}.issubset(reader.fieldnames):
            raise ValueError("The reference CSV needs start,end columns in seconds.")
        refs = []
        for line, row in enumerate(reader, start=2):
            start, end = to_seconds(row["start"]), to_seconds(row["end"])
            if start is None or end is None:
                raise ValueError(f"Line {line} of the reference CSV needs numeric start and end seconds.")
            refs.append((start, end))
    if not refs or any(not (0 <= a < b <= duration) for a, b in refs):
        raise ValueError("Reference rallies must be nonempty and inside the video.")
    refs.sort()
    if any(start < previous_end for (_, previous_end), (start, _) in zip(refs, refs[1:], strict=False)):
        raise ValueError("Reference rallies must not overlap.")
    return refs


def compare_ranges(candidates: list[dict], refs: list[tuple[float, float]]) -> dict:
    """Best single-suggestion coverage of each labeled rally, plus unmatched suggestions."""
    matched = set()
    rallies = []
    for a, b in refs:
        coverage = [max(0, min(b, c["end"]) - max(a, c["start"])) / (b - a) for c in candidates]
        matched.update(i for i, share in enumerate(coverage) if share >= 0.8)
        best = max(coverage, default=0)
        rallies.append(dict(start=a, end=b, coverage=round(best, 3), covered_at_80_percent=best >= 0.8))
    return {"suggested": len(candidates), "references": len(refs),
            "references_with_80_percent_coverage": sum(r["covered_at_80_percent"] for r in rallies),
            "suggestions_without_labeled_match": len(candidates) - len(matched), "rallies": rallies}


def benchmark(args, source: Path) -> None:
    """Compare suggestions with user-labeled full rallies, without uploading anything."""
    duration, _ = probe(source)
    refs = read_reference_rallies(args.labels, duration)
    candidates = propose(motion(source, args.roi), duration, args.max_clips, args.max_clip_seconds)
    print(json.dumps(compare_ranges(candidates, refs), indent=2))


# --- Export ----------------------------------------------------------------
def load_review(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError(f"{Path(path).name} is not a valid review file. "
                         "Download the review again from review.html.") from None


def check_review_shape(manifest) -> None:
    if not isinstance(manifest, dict) or manifest.get("version") != REVIEW_VERSION:
        raise ValueError("Unrecognized review file format. Download the review again from review.html.")
    source = manifest.get("source")
    if not (isinstance(source, dict) and isinstance(source.get("name"), str)
            and is_number(source.get("bytes")) and is_number(source.get("duration"))):
        raise ValueError("The review file is missing its source video details. Download it again from review.html.")
    clips = manifest.get("clips")
    if not isinstance(clips, list) or not all(isinstance(c, dict) for c in clips):
        raise ValueError("The review file's clip list is damaged. Download it again from review.html.")


def approved_clips(manifest, source: Path, duration: float) -> list[tuple[float, float, str, str]]:
    """Validated (start, end, label, note) for approved clips, in the reviewed order."""
    check_review_shape(manifest)
    expected = manifest["source"]
    if (expected["name"] != source.name or expected["bytes"] != source.stat().st_size
            or abs(expected["duration"] - duration) > 0.1):
        raise ValueError(f"Choose the exact original video used for this review ({expected['name']}).")
    out = []
    for number, clip in enumerate(manifest["clips"], start=1):
        if clip.get("approved") is not True:
            continue
        start, end = clip.get("start"), clip.get("end")
        if not (is_number(start) and is_number(end) and 0 <= start < end <= duration + 0.005
                and MIN_CLIP_SECONDS <= end - start <= MAX_CLIP_SECONDS):
            raise ValueError(f"Clip {number}: approved ranges must be {MIN_CLIP_SECONDS}–{MAX_CLIP_SECONDS} "
                             "seconds and within the source.")
        label = clip.get("label")
        if label not in LABELS:
            raise ValueError(f"Clip {number}: unsupported play label. Use one of: {', '.join(LABELS)}.")
        note = " ".join(str(clip.get("note", "")).split())[:NOTE_LIMIT]
        out.append((start, end, label, note))
    if not out:
        raise ValueError("Approve at least one clip in the review page.")
    ordered = sorted(out)
    if any(start < previous[1] - 0.01 for previous, (start, *_) in zip(ordered, ordered[1:], strict=False)):
        raise ValueError("Approved clips overlap. Trim or remove one in the review page.")
    total = sum(end - start for start, end, _, _ in out)
    if total > MAX_REEL_SECONDS:
        raise ValueError(f"Keep the approved reel at or below {MAX_REEL_SECONDS} seconds "
                         f"(currently {total:.1f}).")
    return out


def encode_segment(source: Path, start: float, end: float, with_audio: bool, segment: Path) -> None:
    video_filter = ("scale=1920:1080:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                    "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-threads", "2",
           "-ss", str(start), "-i", str(source), "-t", str(end - start),
           "-map", "0:v:0", "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn",
           "-vf", video_filter, "-filter_threads", "1",
           "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           "-crf", "21", "-maxrate", "6500k", "-bufsize", "13000k"]
    if with_audio:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "128k"]
    else:
        cmd += ["-an"]
    run(cmd + [str(segment)])


def notes_text(clips: list[tuple[float, float, str, str]]) -> str:
    lines = ["Category: Highlights", "", "Suggested title: Volleyball recruiting highlights", "",
             "Source timestamps (review order):"]
    lines += [f"{a:.2f}s–{b:.2f}s | {label}" + (f" | {note}" if note else "") for a, b, label, note in clips]
    return "\n".join(lines) + "\n"


def export(args, source: Path) -> None:
    duration, has_audio = probe(source)
    clips = approved_clips(load_review(args.review), source, duration)
    out = Path(args.out).resolve()
    if out.suffix.lower() != ".mp4":
        raise ValueError("Output filename must end in .mp4.")
    notes = out.with_suffix(".txt")
    if out.exists() or notes.exists():
        raise ValueError(f"{out.name} or {notes.name} already exists. Choose a new filename.")
    if args.keep_audio and not has_audio:
        warn(f"{source.name} has no audio track, so the reel will be silent.")
    with_audio = args.keep_audio and has_audio
    out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".reel-") as folder:
        work = Path(folder)
        for i, (start, end, _, _) in enumerate(clips):
            encode_segment(source, start, end, with_audio, work / f"{i:03}.mp4")
        playlist = work / "concat.txt"
        playlist.write_text("".join(f"file '{i:03}.mp4'\n" for i in range(len(clips))), encoding="utf-8")
        staged = work / "reel.mp4"
        run(["ffmpeg", "-nostdin", "-v", "error", "-f", "concat", "-safe", "1", "-i", str(playlist),
             "-c", "copy", "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", str(staged)])
        final_duration, _ = probe(staged)
        if final_duration > FIELDLEVEL_MAX_SECONDS:
            raise ValueError(f"Finished reel is {final_duration:.1f}s, over FieldLevel's 3-minute limit.")
        if staged.stat().st_size > MAX_REEL_BYTES:
            raise ValueError("Finished reel is too close to FieldLevel's 600MB limit. Shorten it.")
        staged_notes = work / "notes.txt"
        staged_notes.write_text(notes_text(clips), encoding="utf-8")
        if out.exists() or notes.exists():
            raise ValueError(f"{out.name} or {notes.name} appeared while exporting. Choose a new filename.")
        staged.replace(out)
        shutil.move(str(staged_notes), notes)
    print(f"Exported {out} ({final_duration:.1f}s). Nothing was uploaded. Notes: {notes}")


# --- Command line ----------------------------------------------------------
def roi_type(text: str) -> tuple[float, float, float, float]:
    try:
        left, top, right, bottom = map(float, text.split(","))
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise ValueError()
    except ValueError:
        raise argparse.ArgumentTypeError("Use x1,y1,x2,y2 in normalized coordinates 0–1.") from None
    return left, top, right, bottom


def add_detection_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-clips", type=int, choices=range(1, 61), default=18, metavar="1–60",
                        help="Most suggestions to keep (default 18).")
    parser.add_argument("--max-clip-seconds", type=int,
                        choices=range(MIN_SUGGESTION_SECONDS, MAX_CLIP_SECONDS + 1),
                        default=DEFAULT_MAX_SUGGESTION_SECONDS,
                        metavar=f"{MIN_SUGGESTION_SECONDS}–{MAX_CLIP_SECONDS}",
                        help=f"Longest suggestion in seconds (default {DEFAULT_MAX_SUGGESTION_SECONDS}).")
    parser.add_argument("--roi", type=roi_type, default=DEFAULT_ROI,
                        help="Court crop as normalized x1,y1,x2,y2 (default 0.12,0.18,0.88,0.94).")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    detect_cmd = commands.add_parser("detect", help="Suggest clips and write a review page.")
    detect_cmd.add_argument("video")
    detect_cmd.add_argument("--out", default="review-output", help="Folder for review.html.")
    add_detection_options(detect_cmd)

    bench_cmd = commands.add_parser("benchmark", help="Score suggestions against your rally times.")
    bench_cmd.add_argument("video")
    bench_cmd.add_argument("--labels", required=True, help="CSV with start,end seconds per rally.")
    add_detection_options(bench_cmd)

    export_cmd = commands.add_parser("export", help="Cut approved clips into one MP4.")
    export_cmd.add_argument("video")
    export_cmd.add_argument("--review", required=True, help="review.json downloaded from the review page.")
    export_cmd.add_argument("--out", default="fieldlevel-reel.mp4")
    export_cmd.add_argument("--keep-audio", action="store_true", help="Keep the source sound (muted by default).")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    commands = {"detect": detect, "export": export, "benchmark": benchmark}
    try:
        source = Path(args.video).resolve(strict=True)
        if not source.is_file():
            raise ValueError("Choose a local video file.")
        commands[args.command](args, source)
    except FileNotFoundError as err:
        parser.exit(2, f"Error: file not found: {err.filename}\n")
    except (OSError, ValueError) as err:
        parser.exit(2, f"Error: {err}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Stopped.\n")


if __name__ == "__main__":
    main()
