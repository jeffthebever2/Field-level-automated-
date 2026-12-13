"""Measure rally-level retrieval against a frozen, independently watched slice."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from video_verify import real

HEX = re.compile(r"[a-f0-9]{64}")
MAX_BYTES = 8 * 1024 * 1024
DECISIONS = ("candidate_for_review", "hold", "reject")
VERDICTS = ("target_confirmed", "wrong_player", "not_target_play", "unverified")


def read(path):
    with path.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Input exceeds 8 MiB.")
    return data


def interval(row):
    if not isinstance(row, dict):
        raise ValueError("Each slice, rally and proposal must be an object.")
    a, b = row.get("start"), row.get("end")
    if not (real(a) and real(b) and 0 <= a < b):
        raise ValueError("Expected finite, increasing source times.")
    return a, b


def identifier(value):
    return isinstance(value, str) and bool(value.strip())


def evaluate(truth, runs):
    if not isinstance(truth, list) or not truth or not isinstance(runs, list):
        raise ValueError("Expected a nonempty list of watched slices and a list of results.")
    slices, sources, matches = {}, {}, {}
    for w in truth:
        start, end = interval(w)
        sid, match, sha = (w.get(k) for k in ("slice_id", "match_id", "source_sha256"))
        if not all(map(identifier, (sid, match, sha))) or not HEX.fullmatch(sha) or sid in slices:
            raise ValueError("Each slice needs a unique ID, match ID and source SHA-256.")
        if sources.setdefault(sha, match) != match or matches.setdefault(match, sha) != sha:
            raise ValueError("Use one source per match and do not count re-encodes as new matches.")
        if any(sha == other_sha and start < hi and end > lo for lo, hi, other_sha, _ in slices.values()):
            raise ValueError("Watched slices must not overlap.")
        if w.get("coverage") != "continuous_before_proposals" or not isinstance(w.get("rallies"), list):
            raise ValueError("Scout every rally in the continuous slice before seeing proposals.")
        last = start
        rallies = []
        for rally in w["rallies"]:
            a, b = interval(rally)
            label = rally.get("truth")
            if not last <= a < b <= end:
                raise ValueError("Rallies must be ordered, disjoint and inside the slice.")
            if label not in ("target_play", "not_target_play", "unknown"):
                raise ValueError("Invalid rally truth label.")
            last = b
            rallies.append((a, b, label))
        slices[sid] = start, end, sha, rallies

    mapped, totals, seen = {}, Counter(), set()
    for run in runs:
        if not isinstance(run, dict) or not identifier(run.get("slice_id")):
            raise ValueError("Expected a proposal result object with a slice ID.")
        sid = run["slice_id"]
        if sid not in slices or sid in seen or not isinstance(run.get("proposals"), list):
            raise ValueError("Use exactly one proposal list per slice, including empty lists.")
        seen.add(sid)
        lo, hi, sha, rallies = slices[sid]
        if run.get("source_sha256") != sha:
            raise ValueError("Source fingerprint mismatch.")
        ids = set()
        for p in run["proposals"]:
            a, b = interval(p)
            pid, d, verdict = p.get("id"), p.get("decision"), p.get("watched_verdict")
            if not identifier(pid) or pid in ids or d not in DECISIONS or not (a < hi and b > lo):
                raise ValueError("Proposals need unique IDs, valid decisions and slice overlap.")
            ids.add(pid)
            if d == "candidate_for_review" and verdict not in VERDICTS:
                raise ValueError("Independently watch each promoted preview and record its verdict.")
            hits = [(i, a <= x and b >= y) for i, (x, y, _) in enumerate(rallies) if a < y and b > x]
            full = lo <= a and b <= hi and len(hits) == 1 and hits[0][1]
            promoted = d == "candidate_for_review"
            if promoted:
                totals["promoted"] += 1
                if not full:
                    totals["promoted_incomplete_or_multiple_rallies"] += 1
                if verdict == "wrong_player":
                    totals["promoted_wrong_player"] += 1
            for i, _ in hits:
                mapped.setdefault((sid, i), []).append((full, d, verdict))
    if seen != slices.keys():
        raise ValueError("Missing proposal list for a watched slice.")

    for sid, (_, _, _, rallies) in slices.items():
        for i, (_, _, label) in enumerate(rallies):
            totals["rallies"] += 1
            proposals = mapped.get((sid, i), [])
            if label == "unknown":
                totals["unknown"] += 1
                continue
            if label != "target_play":
                totals["negative_rallies"] += 1
                continue
            totals["target_rallies"] += 1
            full = [p for p in proposals if p[0]]
            verified = sum(d == "candidate_for_review" and v == "target_confirmed" for _, d, v in full)
            if not proposals:
                totals["never_proposed"] += 1
            elif not full:
                totals["only_partial_or_multi_rally_proposals"] += 1
            else:
                totals["target_rallies_proposed_complete"] += 1
                if verified:
                    totals["target_rallies_retrieved"] += 1
                    totals["duplicate_verified_previews"] += verified - 1
                elif any(d == "candidate_for_review" for _, d, _ in full):
                    totals["promoted_but_not_verified"] += 1
                else:
                    totals["held_or_rejected_by_gate"] += 1
    tp, pos, proposed, promoted = (totals[k] for k in (
        "target_rallies_retrieved", "target_rallies", "target_rallies_proposed_complete", "promoted"))
    return {"unit": "watched_rally", "matches": len(matches), "slices": len(slices),
            "end_to_end_recall": tp / pos if pos else None,
            "proposal_recall": proposed / pos if pos else None,
            "conditional_gate_recall": tp / proposed if proposed else None,
            "unique_verified_preview_yield": tp / promoted if promoted else None,
            "totals": dict(totals), "publishing": "disabled"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("watched", type=Path)
    p.add_argument("proposals", type=Path)
    p.add_argument("--frozen-sha256", required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    try:
        raw = read(a.watched)
        digest = hashlib.sha256(raw).hexdigest()
        if digest != a.frozen_sha256:
            raise ValueError("Watched manifest changed since it was frozen.")
        result = evaluate(json.loads(raw), json.loads(read(a.proposals)))
        result["watched_sha256"] = digest
        with a.out.open("x", encoding="utf-8") as f:
            f.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    except (ValueError, OSError) as exc:
        p.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
