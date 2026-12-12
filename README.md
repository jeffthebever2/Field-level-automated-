# FieldLevel Automated · volleyball reel builder

[![Tests](https://github.com/jeffthebever2/Field-level-automated-/actions/workflows/tests.yml/badge.svg)](https://github.com/jeffthebever2/Field-level-automated-/actions/workflows/tests.yml)

A local-first tool that suggests clips from an owned or coach-authorized full match,
lets you confirm your own plays, then cuts a recruiting reel. No accounts, uploads,
API keys, or paid AI required. No video is included in this repository.

## Start here

Install Python 3.10+ and FFmpeg with ffprobe and libx264; both executables must be on
your PATH. Use a fixed-camera sideline or endline MP4 if available. Use your original
recording or [download your own upload from YouTube Studio](https://support.google.com/youtube/answer/56100).
A YouTube URL alone is not a video input. For footage on someone else's channel, ask
for a copy and permission to use it. If the camera moves a lot, expect to add clips
manually. An approximate court crop excludes much of the crowd; adjust it if needed.

```sh
python3 reel.py detect "match.mp4" --out review-output
```

1. Open `review-output/review.html` in a browser and pick the same original MP4. It
   stays on your machine. Preview suggestions, edit start/end seconds or use **Set start here** and **Set end here** at the playhead, label plays
   (e.g. Block, Kill, Set / Assist), approve only the plays that show you clearly,
   and use **Move up** to lead with your best play. Add any missed play at the
   playhead. Download a review JSON before closing; **Open saved review** restores it.
2. Export the approved reel:

```sh
python3 reel.py export "match.mp4" --review "review.json" --out "recruiting-reel.mp4"
```

3. In [FieldLevel](https://www.fieldlevel.com/), open your profile, choose **Add Video**,
   select the exported MP4 and categorize it as **Highlights**. The adjacent TXT lists
   play labels and source timestamps. Review the MP4 before posting. See
   [FieldLevel's upload instructions](https://support.fieldlevel.com/en/articles/811785-adding-video-to-an-athlete-s-profile).

## How suggestions work

Frames are sampled at 4 fps and scored by local motion in the court crop.
The detector groups sustained movement and bridges short gaps, then adds lead-in
and follow-through near the quiet boundaries. It suppresses many whole-frame
flashes and cuts and prevents overlapping suggestions. Extended motion is capped
at 34 seconds for review; manually check long rallies and trim any camera movement.
The tool does **not** recognize your jersey, infer a rally boundary, or identify skills.
Camera pans, cuts and sidelines can produce false positives. Quiet plays can be missed.
Use the review to retain the whole play, and use your jersey number in the FieldLevel
description when it makes identification easier.

Optional detection settings: `--max-clips 24 --max-clip-seconds 40 --roi 0.08,0.15,0.93,0.92`.
ROI coordinates are fractions of the frame: left, top, right, bottom.
`--max-clip-seconds` (3–45, default 34) sets the longest suggestion, for long rallies.
Run detect again in a new output directory rather than overwriting a review.

Exports use H.264 MP4, preserve full framing with padding, omit source metadata and
mute source audio by default. Add `--keep-audio` only if appropriate for sharing; if the
source has no sound, export warns and the reel stays silent.
Approved ranges must be non-overlapping, 1–45 seconds each, and at most 175 seconds
total for headroom under FieldLevel's limits ("3 minutes each, up to 600MB", per its
upload instructions). The finished file is kept under 590 MB; no match is published by this tool. FieldLevel documents direct upload and
YouTube/Hudl links, but this project does not assume an authorized upload API or
automate a signed-in account. Never commit footage, review files, notes, or tokens.

## Verification

```sh
python3 -m unittest -v
```
Tests generate synthetic footage, exercise the CLI and validate the output with FFprobe.
They do not measure selection accuracy on real matches or upload to FieldLevel.

### Check how well it works on your match

Make a private CSV of actual rally start/end times (seconds), including a few the
clipper missed. Don't tune and report accuracy on the same match.

```csv
start,end
42.2,51.7
78,92.4
```

```sh
python3 reel.py benchmark "match.mp4" --labels "rallies.csv"
```

It reports the best single suggestion's time coverage for each labeled rally,
how many cover at least 80% of a reference, and how many suggestions don't match
the labeled set. Unmatched is **not** necessarily wrong if you didn't label
every rally. This measures time coverage, not player identification or highlight quality.

Run `node test_review.cjs` for a scripted review-handler test (Node 18+). This test uses a simulated DOM, not a browser.
GitHub Actions runs both test suites on every push and pull request (Python 3.10 and 3.13 with FFmpeg).
