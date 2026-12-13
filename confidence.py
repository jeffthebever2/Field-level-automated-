"""Evidence gate for volleyball recruiting candidates. Never posts or approves clips."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path

VERSION = "volleyball-evidence-v1"
ACTIONS = {"serve", "kill", "block", "set", "assist", "dig", "receive"}
IDENTITY_WINDOW = 1.25
MIN_READ_CONFIDENCE = .85
MIN_ACTION_CONFIDENCE = .8
MAX_TRACK_GAP = .35
MAX_EVIDENCE_BYTES = 8 * 1024 * 1024


def numeric(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def unit(value):
    return numeric(value) and 0 <= value <= 1


def tag(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 128


def team_label(value):
    return " ".join(value.casefold().split()) if tag(value) else ""


def obj(value):
    return value if isinstance(value, dict) else {}


def alignment_state(rotation):
    """Compare same-team-order landmarks at the claimed alignment, not rally cuts."""
    a = obj(rotation.get("score_anchor"))
    log_set, video_set = a.get("log_set"), a.get("video_set")
    log_score, video_score = a.get("log_score"), a.get("video_score")

    def score_pair(value):
        return (isinstance(value, list) and len(value) == 2
                and all(type(x) is int and 0 <= x <= 99 for x in value))

    if not (a.get("same_team_order") is True
            and all(type(x) is int and 1 <= x <= 9 for x in (log_set, video_set))
            and score_pair(log_score) and score_pair(video_score)):
        return "unknown"
    return "matched" if (log_set, log_score) == (video_set, video_score) else "conflict"


def assess(c, team, number, duration):
    """Gates are independent. Reported detector scores are thresholds, not probabilities."""
    team = team_label(team)
    hard, hold = [], []
    stages = {"rally": "unknown", "rotation": "unknown", "identity": "unknown",
              "action": "unknown"}
    start, end = c.get("start"), c.get("end")
    time_ok = numeric(start) and numeric(end) and 0 <= start < end <= duration and 1 <= end-start <= 45
    if not time_ok:
        hard.append("invalid_clip_range")
    rally = obj(c.get("rally"))
    serve, point = rally.get("serve"), rally.get("point")
    phase = rally.get("phase")
    rally_times = numeric(serve) and numeric(point) and 0 <= serve < point <= duration
    if phase in ("timeout", "between_sets", "warmup", "replay", "dead_ball"):
        hard.append("not_live_rally")
        stages["rally"] = "contradicted"
    elif phase != "live" or not tag(rally.get("key")) or not rally_times or \
         rally.get("score_steps") != 1 or type(rally.get("score_steps")) is not int or \
         rally.get("bounds_source") not in ("ball_and_score", "human_video_and_score"):
        hold.append("rally_start_and_outcome_not_corroborated")
    elif time_ok and (start > serve or end < point):
        hard.append("clip_cuts_off_rally")
        stages["rally"] = "contradicted"
    elif time_ok and (serve-start > 2.5 or end-point > 4.0):
        hold.append("trim_excess_outside_rally")
    elif time_ok:
        stages["rally"] = "supported"

    rotation = obj(c.get("rotation"))
    if rotation.get("status") in ("bench", "subbed_out", "mixed"):
        hard.append("bench_or_substitution_boundary")
        stages["rotation"] = "contradicted"
    elif not (rotation.get("status") == "on" and rotation.get("covers_rally") is True
              and rotation.get("source") in ("substitution_log_aligned_to_video", "human_lineup_review")):
        hold.append("whole_rally_rotation_unknown")
    elif rotation["source"] == "substitution_log_aligned_to_video" and (
            alignment := alignment_state(rotation)) != "matched":
        hold.append("substitution_score_conflicts_with_video" if alignment == "conflict"
                    else "substitution_score_alignment_unverified")
        if alignment == "conflict":
            stages["rotation"] = "contradicted"
    else:
        stages["rotation"] = "supported"

    action, track = obj(c.get("action")), obj(c.get("track"))
    when, track_id = action.get("time"), action.get("track_id")
    action_time_ok = rally_times and numeric(when) and serve <= when <= point
    track_conflict = track.get("switched") is True
    if track_conflict:
        hold.append("track_switch_near_action")
    if not tag(track_id) or track.get("id") != track_id or track.get("switched") is not False or \
       track.get("on_court_at_action") is not True or not numeric(track.get("max_gap")) or \
       not 0 <= track["max_gap"] <= MAX_TRACK_GAP:
        hold.append("action_track_not_continuous_on_court")
    sources = action.get("sources")
    modalities = {x for x in sources if isinstance(x, str)} if isinstance(sources, list) else set()
    action_supported = (isinstance(action.get("kind"),str) and action["kind"] in ACTIONS and action_time_ok and tag(track_id)
                        and unit(action.get("confidence")) and action["confidence"] >= MIN_ACTION_CONFIDENCE
                        and ({"ball_trajectory","pose_timing"} <= modalities
                             or "human_verified_contact" in modalities))
    if action.get("kind") == "no_involvement":
        hard.append("not_involved_in_play")
        stages["action"] = "contradicted"
    elif not action_supported:
        hold.append("player_contact_not_corroborated")
    else:
        stages["action"] = "supported"

    reads = c.get("jersey_reads")
    reads = reads if isinstance(reads, list) else []
    target_times = set()
    identity_conflict = False
    competition = set()
    for r in reads:
        r = obj(r)
        t, nr, tid, q = r.get("time"), r.get("number"), r.get("track_id"), r.get("confidence")
        if not (numeric(t) and numeric(when) and abs(t-when) <= IDENTITY_WINDOW
                and r.get("legible") is True and unit(q) and q >= MIN_READ_CONFIDENCE
                and type(nr) is int and 0 <= nr <= 99 and tag(tid)):
            continue
        affiliation = team_label(r.get("team"))
        if not affiliation:
            continue
        if tid == track_id:
            if affiliation != team or nr != number:
                identity_conflict = True
            else:
                target_times.add(round(t,3))
        elif affiliation == team and nr == number:
            competition.add(tid)
    bracketed = any(t <= when-.05 for t in target_times) and any(t >= when+.05 for t in target_times) \
        if numeric(when) else False
    if identity_conflict or competition:
        hold.append("conflicting_number_team_or_track")
        stages["identity"] = "contradicted"
    elif track_conflict or not bracketed or len(target_times)<2 or max(target_times)-min(target_times)<.15:
        hold.append("readable_target_number_missing_around_action")
    else:
        stages["identity"] = "supported"

    decision = "reject" if hard else "hold" if hold else "candidate_for_review"
    return {"id":c.get("id"), "decision":decision, "stages":stages,
            "reasons":hard+hold, "local_number_reads":len(target_times),
            "range":[start,end]}


def audit(packet, team, number, duration):
    if not team_label(team) or type(number) is not int or not 0 <= number <= 99:
        raise ValueError("Provide a team and an integer jersey number from 0 to 99.")
    if not numeric(duration) or duration<=0:
        raise ValueError("Invalid source duration.")
    rows = packet.get("candidates")
    if not isinstance(rows,list) or len(rows)>1000 or any(not isinstance(r,dict) or not tag(r.get("id")) for r in rows):
        raise ValueError("Up to 1,000 candidate objects with nonempty IDs are required.")
    if len({r["id"] for r in rows})!=len(rows):
        raise ValueError("Candidate IDs must be unique.")
    checked = [assess(r,team,number,duration) for r in rows]
    same = {}
    for row,result in zip(rows,checked):
        if result["decision"]=="candidate_for_review":
            same.setdefault(row["rally"]["key"],[]).append((row,result))
    for group in same.values():
        group.sort(key=lambda pair:(pair[0]["end"]-pair[0]["start"],pair[0]["id"]))
        for _, result in group[1:]:
            result["decision"]="hold"
            result["reasons"].append("duplicate_rally")
    return {"policy":VERSION,"target":{"team":team,"number":number},
            "counts":dict(Counter(x["decision"] for x in checked)),
            "results":checked,"publishing":"disabled"}


def benchmark(report, labels):
    """Keep labels independent; compare with the baseline that promotes every candidate."""
    labels = obj(labels)
    results = report["results"]
    ids = {r["id"] for r in results}
    if not labels or not labels.keys()<=ids or any(x not in ("target_play","not_target_play") for x in labels.values()):
        raise ValueError("Labels must independently name known candidate IDs and a valid class.")
    d = {r["id"]:r["decision"] for r in results if r["id"] in labels}
    positives = sum(x=="target_play" for x in labels.values())
    tp = sum(x=="target_play" and d[k]=="candidate_for_review" for k,x in labels.items())
    fp = sum(x=="not_target_play" and d[k]=="candidate_for_review" for k,x in labels.items())
    return {"scope":"labeled_proposals_only","labeled":len(labels),"true_candidates":tp,"false_candidates":fp,
            "held":sum(x=="hold" for x in d.values()),"positive_cases":positives,
            "precision":tp/(tp+fp) if tp+fp else None,
            "recall":tp/positives if positives else None,
            "baseline_promote_all_false_candidates":len(labels)-positives}


def review_manifest(report, packet, source, duration):
    labels={"serve":"Serve","kill":"Kill","block":"Block","dig":"Dig","receive":"Other",
            "set":"Set / Assist","assist":"Set / Assist"}
    passed={r["id"] for r in report["results"] if r["decision"]=="candidate_for_review"}
    return {"version":1,"source":{"name":source.name,"bytes":source.stat().st_size,"duration":duration},
            "clips":[{"start":r["start"],"end":r["end"],"label":labels[r["action"]["kind"]],
                      "note":"Evidence gate passed; review before approving.","approved":False}
                     for r in packet["candidates"] if r["id"] in passed]}


def fingerprint(path):
    data = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda:source.read(1024*1024),b""):
            data.update(block)
    return data.hexdigest()


def read_json(path):
    if path.stat().st_size>MAX_EVIDENCE_BYTES:
        raise ValueError("Evidence file exceeds 8 MiB.")
    p = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(p,dict):
        raise ValueError("Expected a JSON object.")
    return p


def main():
    from reel import probe
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("--evidence",type=Path,required=True)
    p.add_argument("--team",required=True)
    p.add_argument("--number",required=True,type=int)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--labels",type=Path)
    p.add_argument("--review-html",type=Path,help="Optional shortlist; every clip stays unchecked.")
    a=p.parse_args()
    try:
        packet=read_json(a.evidence)
        if packet.get("schema")!=1 or packet.get("sha256")!=fingerprint(a.source):
            raise ValueError("Evidence is not bound to this exact source video.")
        duration,_=probe(a.source)
        result=audit(packet,a.team,a.number,duration)
        if a.labels:
            labels=read_json(a.labels)
            if labels.get("sha256")!=packet["sha256"]:
                raise ValueError("Benchmark labels are not bound to this source.")
            result["benchmark"]=benchmark(result,labels.get("labels"))
        if a.review_html and (a.review_html.resolve()==a.out.resolve() or a.review_html.exists()):
            raise ValueError("Choose an unused path for the shortlist review.")
        with a.out.open("x",encoding="utf-8") as out:
            out.write(json.dumps(result,ensure_ascii=True,indent=2)+"\n")
        if a.review_html:
            manifest=review_manifest(result,packet,a.source,duration)
            template=Path(__file__).with_name("review.html").read_text(encoding="utf-8")
            embedded=json.dumps(manifest,ensure_ascii=True).replace("<",r"<")
            with a.review_html.open("x",encoding="utf-8") as out:
                template=template.replace("No strong motion peaks. Play the video and add your own clips.",
                                          "No candidate passed the evidence checks. See the confidence report.")
                out.write(template.replace("__EMBED_MANIFEST__",embedded))
        print(json.dumps(result["counts"],sort_keys=True))
    except (ValueError,OSError,KeyError,TypeError) as exc:
        p.exit(1,f"{exc}\n")


if __name__=="__main__":
    main()
