"""Screen experimental ball tracks and evaluate human-reviewed release holdouts."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re

POLICY = "volleyball-video-review-v1"
HARD_CASES = ("bench", "wrong_player", "partial_rally", "unreadable", "track_switch", "wrong_court")
MIN_MATCHES, MIN_POSITIVES, MIN_NEGATIVES = 3, 20, 40


def real(v):
    if type(v) not in (float,int):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def track(samples, width, height, anchor, corridor, *, max_speed=1.5, max_gap=.18):
    """Preserve one human-anchored segment; never reattach across a loss.
    Candidate tracking only. Coordinates alone prove neither identity nor contact.
    """
    if not all(real(x) and 0<x<=16384 for x in (width,height)):
        raise ValueError("Invalid frame size.")
    if not isinstance(corridor,(list,tuple)) or len(corridor)!=4 or not all(real(x) for x in corridor):
        raise ValueError("Use a four-coordinate, frame-calibrated ball corridor.")
    x1,y1,x2,y2=corridor
    if not 0<=x1<x2<=width or not 0<=y1<y2<=height:
        raise ValueError("Ball corridor must lie inside this frame.")
    if not isinstance(anchor,(list,tuple)) or len(anchor)!=3 or not all(real(x) for x in anchor):
        raise ValueError("Use one independently watched time and ball location as the anchor.")
    ta,xa,ya=anchor
    if ta<0 or not (x1<=xa<=x2 and y1<=ya<=y2):
        raise ValueError("Anchor is outside the allowed scene.")
    if not (real(max_speed) and max_speed>0 and real(max_gap) and max_gap>0):
        raise ValueError("Track limits must be finite and positive.")
    status="awaiting_anchor"
    rows=[]
    previous=None
    last_t=-1
    diagonal=math.hypot(width,height)
    for row in samples:
        if not isinstance(row,(list,tuple)) or len(row)!=3:
            raise ValueError("Each observation needs time, x and y.")
        t,x,y=row
        if not real(t) or t<0 or t<=last_t:
            raise ValueError("Observation times must be strictly increasing.")
        last_t=t
        if x is not None and (not real(x) or not 0<=x<=width) or \
           y is not None and (not real(y) or not 0<=y<=height):
            raise ValueError("Invalid observation coordinates.")
        if (x is None)!=(y is None):
            raise ValueError("An observation needs both coordinates or neither.")
        inside=x is not None and x1<=x<=x2 and y1<=y<=y2
        if status=="awaiting_anchor":
            if t>ta+.06:
                status="lost"
                decision="anchor_not_found"
            elif abs(t-ta)<=.06 and inside and math.hypot(x-xa,y-ya)<=.025*diagonal:
                status="tracking"
                previous=(t,x,y)
                decision="anchored"
            else:
                decision="no_anchor_yet"
        elif status=="lost":
            decision="needs_new_anchor"
        else:
            pt,px,py=previous
            if t-pt>max_gap:
                status="lost"
                decision="gap"
            elif x is None:
                decision="missing"
            elif not inside:
                status="lost"
                decision="wrong_court_or_outside_corridor"
            elif math.hypot(x-px,y-py)/max(t-pt,.001)>max_speed*diagonal:
                status="lost"
                decision="geometric_jump"
            else:
                previous=(t,x,y)
                decision="provisional"
        rows.append({"time":t,"x":x,"y":y,"decision":decision})
    return {"policy":POLICY,"rows":rows,"counts":dict(Counter(x["decision"] for x in rows)),
            "contact_verified":False}


def readiness(watches):
    """Score watched examples; use retrieval_audit.py for end-to-end recall."""
    if not isinstance(watches,list):
        raise ValueError("Expected a list of held-out matches.")
    matches=set()
    errors=[]
    totals=Counter()
    coverage=Counter()
    for w in watches:
        if not isinstance(w,dict):
            raise ValueError("Each match result must be an object.")
        digest=w.get("source_sha256")
        rows=w.get("examples")
        if not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest) or digest in matches:
            raise ValueError("Every held-out match needs a distinct source SHA-256.")
        if w.get("split")!="holdout" or not isinstance(rows,list) or not rows:
            raise ValueError("Use nonempty holdout examples only.")
        matches.add(digest)
        seen=set()
        windows=[]
        for row in rows:
            if not isinstance(row,dict):
                raise ValueError("Each verification example must be an object.")
            label, decision, ident = row.get("truth"),row.get("decision"),row.get("id")
            start,end=row.get("start"),row.get("end")
            if not isinstance(ident,str) or not ident.strip() or ident in seen or \
               not (real(start) and real(end) and 0<=start<end) or row.get("watched") is not True:
                raise ValueError("Each example needs a unique ID, watched=True, and source time range.")
            if label not in ("target_play","not_target_play","unknown") or \
               decision not in ("candidate_for_review","hold","reject"):
                raise ValueError("Unknown verification label or decision.")
            seen.add(ident)
            windows.append((start,end))
            totals["examples"]+=1
            if label=="unknown":
                totals["unknown"]+=1
                if decision=="candidate_for_review":
                    totals["unknown_promoted"]+=1
                continue
            is_target=label=="target_play"
            totals["positives" if is_target else "negatives"]+=1
            if not is_target:
                tags=row.get("cases",[])
                if not isinstance(tags,list) or any(t not in HARD_CASES for t in tags):
                    raise ValueError("Invalid hard-case category.")
                for name in set(tags):
                    coverage[name]+=1
            if decision=="candidate_for_review":
                totals["true_promoted" if is_target else "false_promoted"]+=1
            if decision=="hold":
                totals["held"]+=1
        ordered=sorted(windows)
        if any(right[0]<left[1] for left,right in zip(ordered,ordered[1:])):
            raise ValueError("Overlapping windows do not count as independent watched examples.")
    if len(matches)<MIN_MATCHES: errors.append("need_more_distinct_holdout_matches")
    if totals["positives"]<MIN_POSITIVES: errors.append("need_more_verified_target_plays")
    if totals["negatives"]<MIN_NEGATIVES: errors.append("need_more_verified_negative_examples")
    if totals["false_promoted"]: errors.append("known_negative_was_promoted")
    if totals["unknown_promoted"]: errors.append("unverified_play_was_promoted")
    missing=[x for x in HARD_CASES if coverage[x]<2]
    if missing: errors.append("insufficient_hard_case_coverage")
    recall=totals["true_promoted"]/totals["positives"] if totals["positives"] else None
    promoted=totals["true_promoted"]+totals["false_promoted"]
    precision=totals["true_promoted"]/promoted if promoted else None
    if recall is None or recall<.7: errors.append("target_recall_not_proven")
    if precision is None or precision<.95: errors.append("target_precision_not_proven")
    return {"policy":POLICY,"review_only_ready_for_pilot":not errors,"publishing":"disabled",
            "scope":"watched_example_set","matches":len(matches),"totals":dict(totals),"precision":precision,"recall":recall,
            "missing_hard_cases":missing,"blockers":errors}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    ball=sub.add_parser("track")
    ball.add_argument("input",type=Path)
    ball.add_argument("--size",type=int,nargs=2,required=True)
    ball.add_argument("--anchor",type=float,nargs=3,required=True)
    ball.add_argument("--corridor",type=float,nargs=4,required=True)
    ball.add_argument("--out",type=Path,required=True)
    review=sub.add_parser("readiness")
    review.add_argument("input",type=Path)
    review.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    try:
        if a.input.stat().st_size>8*1024*1024:
            raise ValueError("Input exceeds 8 MiB.")
        data=json.loads(a.input.read_text(encoding="utf-8"))
        if not isinstance(data,list):
            raise ValueError("Expected a JSON array.")
        result=(track(data,*a.size,a.anchor,a.corridor) if a.command=="track" else readiness(data))
        with a.out.open("x",encoding="utf-8") as f:
            f.write(json.dumps(result,indent=2,ensure_ascii=True)+"\n")
        print(json.dumps({k:v for k,v in result.items() if k!="rows"},sort_keys=True))
    except (ValueError,OSError,TypeError) as exc:
        p.exit(1,f"{exc}\n")

if __name__=="__main__":
    main()
