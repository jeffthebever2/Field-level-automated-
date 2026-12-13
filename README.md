# FieldLevel Automated · volleyball reel builder

A local-first tool that suggests clips from an owned or coach-authorized full match,
lets you confirm your own plays, then cuts a recruiting reel. No accounts, uploads,
API keys, or paid AI required. No video is included in this repository.

## Start here

Install Python 3.10+ and FFmpeg with ffprobe and libx264; both executables must be on
your PATH. Use a fixed-camera sideline or endline MP4 if available. Use your original
recording or [download your own upload from YouTube Studio](https://support.google.com/youtube/answer/56100).
For authorized public YouTube links, use the [queue below](#automatic-youtube-intake).
For other footage, use an original you have permission to clip. If the camera moves a lot, expect to add clips
manually. An approximate court crop excludes much of the crowd; adjust it if needed.

```sh
python3 reel.py detect "match.mp4" --out review-output
```

1. Open `review-output/review.html` in a browser and pick the same original MP4. It
   stays on your machine. Preview suggestions, edit start/end seconds or use **Set start here** and **Set end here** at the playhead, label plays
   (e.g. Block, Kill, Set / Assist), approve only the plays that show you clearly,
   and use **Move up** to lead with your best play. Add any missed play at the
   playhead. Use **Save draft** to keep unfinished edits, and **Open saved review** to resume.
   Play each bounded preview through before including it. Changing a boundary
   or play label clears approval and removes the old evidence note. Review the
   edited cut before including it again. Reordering and editing a personal note do not clear
   approval. Old drafts without exact-cut approvals reopen unchecked.
   Use **Download export plan** after approving at least one clip; unchecked
   clips are not exported.
2. Export the approved reel:

```sh
python3 reel.py export "match.mp4" --review "review.json" --out "recruiting-reel.mp4"
```

3. In [FieldLevel](https://www.fieldlevel.com/), open your profile, choose **Add Video**,
   select the exported MP4 and categorize it as **Highlights**. The adjacent TXT lists
   play labels and source timestamps. Review the MP4 before posting. See
   [FieldLevel's upload instructions](https://support.fieldlevel.com/en/articles/811785-adding-video-to-an-athlete-s-profile).

## Automatic YouTube intake

Install a current [yt-dlp](https://github.com/yt-dlp/yt-dlp) and its documented
YouTube dependencies alongside FFmpeg. Deno is picked by yt-dlp by default;
intake explicitly enables an installed Node.js when Deno is absent.
Queue only public matches you have permission
to download and reuse. Copying another match link into the queue does not require a
manual export. Start one worker on a machine you can leave running:

```sh
python3 intake.py add --authorized "https://www.youtube.com/watch?v=VIDEO_ID"
python3 intake.py worker --watch
python3 intake.py status
```

The SQLite queue deduplicates watch and live URLs for the same video and survives
restarts. It waits for a finished archive, retries transient failures with
increasing delays, verifies duration and decodes frames near both ends before
creating a review. For a scheduled service, invoke `worker` without `--watch`
to process due jobs and exit. Results live in the private
`~/.fieldlevel-intake/VIDEO_ID/result` directory. Open the review page shown by
`status` and select the adjacent `match.mp4`. Do not put the queue directory
on a public web server or in Git.

This does not bypass sign-in, access restrictions or media denials. A job can
fail without obtaining video. It also does not identify your jersey automatically
or publish to a FieldLevel account. Only approve plays that show you clearly.

## Smooth clip playback

If jumping around the full match is choppy, make local playback copies first:

```sh
python3 playback.py "match.mp4" --review "review-output/review.html" --out "local-playback"
```

Open `local-playback/watch.html` in Edge or Chrome. Each button plays a
separate short MP4 with one-second keyframes, without seeking into the full
match. The player has no network connection or upload action. These are just
candidate previews; use the main review to trim, approve and export. In that
review, **Play without clip limit** resumes normal playback from where you are.
The original footage is never changed. Keep playback files private and out of Git.

## How suggestions work

Frames are sampled at 4 fps and scored by local motion in the court crop.
The detector groups sustained movement and bridges short gaps, then adds lead-in
and follow-through near the quiet boundaries. It suppresses many whole-frame
flashes and cuts and prevents overlapping suggestions. Extended motion is capped
for review; manually check long rallies and trim any camera movement.
The tool does **not** recognize your jersey, infer a rally boundary, or identify skills.
Camera pans, cuts and sidelines can produce false positives. Quiet plays can be missed.
Use the review to retain the whole play, and use your jersey number in the FieldLevel
description when it makes identification easier.

Optional detection settings: `--max-clips 24 --roi 0.08,0.15,0.93,0.92`.
ROI coordinates are fractions of the frame: left, top, right, bottom.
Run detect again in a new output directory rather than overwriting a review.

Exports use H.264 MP4, preserve full framing with padding, omit source metadata and
mute source audio by default. Add `--keep-audio` only if appropriate for sharing.
Approved ranges must be non-overlapping, 1–45 seconds each, and at most 175 seconds
total for headroom under FieldLevel's 3-minute cap. The output is checked against the
size cap; no match is published by this tool. FieldLevel documents direct upload and
YouTube/Hudl links, but this project does not assume an authorized upload API or
automate a signed-in account. Never commit footage, review files, notes, or tokens.

## Confidence gate for player highlights

The motion previews above are **not** recruiting highlights. The optional evidence
gate creates a narrower review only when the input includes a whole real rally,
on-court rotation, a continuous on-court track, legible team/number observations
on both sides of the action, and separate evidence of the player's contact.
Bench footage, non-play and cut-off rallies reject. Missing or conflicting signals
hold, even when individual models give high scores. No percentage is presented as a
calibrated likelihood, and passing the gate does not approve or post a clip.

```sh
python3 confidence.py match.mp4 --team "Your Club" --number 4   --evidence private-evidence.json --out confidence-report.json   --review-html shortlist.html --labels private-holdout-labels.json
```

Evidence is an optional local input, not automatically extracted by the motion tool.
It has schema 1, the exact video's `sha256`, and a list of `candidates`. Each
candidate supplies an ID, start/end seconds, and independent `rally`, `rotation`,
`track`, `action`, and `jersey_reads` records (see the synthetic example in
`test_confidence.py`). Do not generate invented values to force a pass.
Missing fields may be omitted and will hold. Keep the files and real match labels out
of Git. All clips on the optional shortlist still start unchecked.

For log-based rotation, include a `rotation.score_anchor` with the set and score
as seen in each source (`log_set`, `video_set`, `log_score`, `video_score`).
Enter the two scores in the same team order and only then set
`same_team_order: true`. Use a stable score at the claimed lineup landmark,
not the moment of a score graphic animation. A missing or mismatched anchor
holds the clip; never silently shift it to the nearest matching score.
This comparison is a cross-check, not proof that the rotation covers a rally.
For independently watched lineup evidence, use `human_lineup_review` instead.


For the improvement loop, label a **separate held-out match** with
`target_play` / `not_target_play` per candidate (same video `sha256`, under a
`labels` map). Include bench time, opponent jersey collisions, substitutions,
unreadable digits, tracker swaps, partial rallies, and real positives. The report
compares false candidates with promoting all candidates, and shows precision,
recall **among labeled proposals**, and holds separately. This does not count
plays that the detector never proposed. Do not score unknowns as negatives or change the
thresholds against the held-out match. An empty shortlist is not proof of accuracy.

## Video verification before a review-only pilot

Test an experimental ball track with a **watched**, independent anchor and a
scene-specific corridor. Each observation is `[time_s, x, y]` in source pixels,
or `[time_s, null, null]` for missing. The diagnostic stops the trace at a long
gap, a jump, or a neighboring-court observation. It never gives credit for contact.

```sh
python3 video_verify.py track local-observations.json --size 1280 720 \
  --anchor 10.2 640 300 --corridor 160 120 1130 660 --out local-track-audit.json
python3 video_verify.py readiness independent-watches.json --out pilot-readiness.json
```

The readiness input is a list of held-out match objects with distinct
`source_sha256`, `split: "holdout"`, and labeled, independently watched
`examples` (see the synthetic schema in `test_video_verify.py`). A small or
negative-only audit does not pass. The pilot requires distinct matches, real
positives and negatives, no promoted wrong or unknown examples, and coverage of
bench, wrong-player, partial-rally, unreadable-number, identity-switch, and
wrong-court cases. The thresholds are release rules, not estimated guarantees,
and passing still permits **only a review-only pilot**, not public posting.
Keep observations, watch notes, and footage private.


### End-to-end recall: count clips that were never proposed

Before opening detector output, independently watch a continuous slice of a
different match. Log all complete rallies from serve to outcome, including
rallies without the target player and those too unclear to label. Record the
SHA-256 of this manifest before opening suggestions, using the history of
the review to establish the order; a checksum alone does not establish it.
Use a stable match ID rather than treating a re-encode as another game.

```sh
python3 retrieval_audit.py watched.json proposals.json \
  --frozen-sha256 "$FROZEN_SHA256" --out retrieval-report.json
```

Both inputs are JSON arrays. Each watched slice has `slice_id`, `match_id`,
`source_sha256`, `start`, `end`, `coverage: "continuous_before_proposals"`,
and `rallies` with `start`, `end`, and `truth` (`target_play`,
`not_target_play`, or `unknown`). Use absolute source seconds. Choose slice
boundaries with room for preview padding. For **each** slice, provide its
`slice_id`, the same `source_sha256`, and all overlapping `proposals` from
before the confidence gate, including the held and rejected ones. Use an
explicit empty array if none were generated. Each proposal needs `id`,
`start`, `end`, and `decision` (`candidate_for_review`, `hold`, or `reject`).
Independently watch each promoted preview and add its `watched_verdict`:
`target_confirmed`, `wrong_player`, `not_target_play`, or `unverified`.

The report separates never proposed, incomplete, held/rejected and promoted
but unverified. It credits at most one full, watched preview per true target
rally. One of two target rallies found is 50% end-to-end recall even if the
conditional gate score is 100%. This is a rally metric, not a count of every
ball contact or proof that unknown rallies were clean. Keep separately
selected stress cases outside this recall denominator; run both the pilot
readiness check and this audit before drawing a real-match conclusion.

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
the labeled set. It also reports review duration, time outside the labeled rallies,
and suggestions bundling multiple labeled rallies. Unmatched or outside time is
**not** necessarily wrong if you didn't label
every rally. This measures time coverage, not player identification or highlight quality.

Run `node test_review.cjs` for a scripted review-handler test (Node 18+). This test uses a simulated DOM, not a browser.
