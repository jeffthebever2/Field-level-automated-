import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import confidence as g

def case():
    return {"id":"sample","start":4,"end":16,
            "rally":{"phase":"live","key":"1:8-4","serve":5,"point":14,"score_steps":1,"bounds_source":"ball_and_score"},
            "rotation":{"status":"on","covers_rally":True,"source":"substitution_log_aligned_to_video",
                        "score_anchor":{"same_team_order":True,"log_set":1,"video_set":1,
                                        "log_score":[8,4],"video_score":[8,4]}},
            "track":{"id":"p9","switched":False,"max_gap":.1,"on_court_at_action":True},
            "action":{"time":10,"track_id":"p9","kind":"block","confidence":.94,"sources":["pose_timing","ball_trajectory"]},
            "jersey_reads":[{"time":t,"track_id":"p9","team":"Home Club","number":4,"legible":True,"confidence":.92}
                            for t in [9.7,10.5]]}

class GateTest(unittest.TestCase):
    def report(self,c):
        return g.assess(c,"home club",4,65)

    def test_full_positive_is_review_only(self):
        report=g.audit({"candidates":[case()]}," Home  Club ",4,65)
        self.assertEqual(report["results"][0]["decision"],"candidate_for_review")
        self.assertEqual(report["publishing"],"disabled")
        with tempfile.TemporaryDirectory() as t:
            src=Path(t)/"source.mp4";src.write_bytes(b"source")
            m=g.review_manifest(report,{"candidates":[case()]},src,65)
            self.assertEqual(len(m["clips"]),1)
            self.assertFalse(m["clips"][0]["approved"])

    def test_known_nonplay_bench_and_no_contact_block_even_with_perfect_scores(self):
        for field,key,v,reason in [
                ("rally","phase","timeout","not_live_rally"),
                ("rally","phase","between_sets","not_live_rally"),
                ("rally","phase","replay","not_live_rally"),
                ("rotation","status","bench","bench_or_substitution_boundary"),
                ("rotation","status","mixed","bench_or_substitution_boundary"),
                ("action","kind","no_involvement","not_involved_in_play")]:
            with self.subTest(field=field,value=v):
                c=case();c[field][key]=v
                r=self.report(c)
                self.assertEqual(r["decision"],"reject")
                self.assertIn(reason,r["reasons"])

    def test_single_point_with_delayed_score_needs_action_and_boundary(self):
        for field,key,v,reason in [
                ("rally","score_steps",2,"rally_start_and_outcome_not_corroborated"),
                ("rally","bounds_source","score_only","rally_start_and_outcome_not_corroborated"),
                ("action","sources",["pose_timing"],"player_contact_not_corroborated"),
                ("action","time",14.01,"player_contact_not_corroborated"),
                ("rotation","covers_rally",False,"whole_rally_rotation_unknown"),
                ("track","max_gap",.8,"action_track_not_continuous_on_court"),
                ("track","switched",True,"track_switch_near_action")]:
            with self.subTest(field=field,value=v):
                c=case();c[field][key]=v
                r=self.report(c)
                self.assertEqual(r["decision"],"hold")
                self.assertIn(reason,r["reasons"])
        for change in ({"start":6},{"end":13}):
            self.assertIn("clip_cuts_off_rally",self.report(case()|change)["reasons"])

    def test_substitution_score_anchor_must_be_verified(self):
        for values, reason in [
                ({"video_score":[8,6]}, "substitution_score_conflicts_with_video"),
                ({"video_set":2}, "substitution_score_conflicts_with_video"),
                ({"same_team_order":False}, "substitution_score_alignment_unverified"),
                ({"video_score":[True,4]}, "substitution_score_alignment_unverified"),
                ({"log_score":None}, "substitution_score_alignment_unverified")]:
            with self.subTest(values=values):
                c=case()
                c["rotation"]["score_anchor"].update(values)
                result=self.report(c)
                self.assertEqual(result["decision"],"hold")
                self.assertIn(reason,result["reasons"])
        c=case()
        del c["rotation"]["score_anchor"]
        self.assertIn("substitution_score_alignment_unverified",self.report(c)["reasons"])
        c["rotation"]["source"]="human_lineup_review"
        self.assertEqual(self.report(c)["decision"],"candidate_for_review")

    def test_identity_controls(self):
        for key, value in [("legible",False),("time",1),("confidence",.4)]:
            c=case()
            c["jersey_reads"][1][key]=value
            self.assertEqual(self.report(c)["decision"],"hold")
        c=case()
        c["jersey_reads"][1]["time"]=9.6
        self.assertEqual(self.report(c)["decision"],"hold")
        for update in [{"team":"Opponent"},{"number":14},{"track_id":"someone-else"}]:
            c=case()
            c["jersey_reads"].append(c["jersey_reads"][1]|update)
            self.assertIn("conflicting_number_team_or_track",self.report(c)["reasons"])

    def test_unknown_and_bad_types_do_not_clear(self):
        self.assertEqual(self.report({"start":1,"end":12})["decision"],"hold")
        c=case();c["action"]["kind"]={}
        self.assertEqual(self.report(c)["decision"],"hold")
        for v in (True,float("nan"),float("inf"),10**4000):
            self.assertEqual(self.report(case()|{"start":v})["decision"],"reject")

    def test_duplicate_point_and_independent_metrics(self):
        a=case();b=copy.deepcopy(a)|{"id":"longer","end":17};c=case()|{"id":"bench","rotation":{"status":"bench"}}
        r=g.audit({"candidates":[a,b,c]},"Home Club",4,65)
        self.assertEqual(r["counts"],{"candidate_for_review":1,"hold":1,"reject":1})
        self.assertIn("duplicate_rally",r["results"][1]["reasons"])
        q=g.benchmark(r,{"sample":"target_play","longer":"target_play","bench":"not_target_play"})
        self.assertEqual((q["precision"],q["recall"],q["baseline_promote_all_false_candidates"]),(1,.5,1))
        with self.assertRaises(ValueError):
            g.benchmark(r,{"missing":"target_play"})

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg")
    def test_cli_source_binding_and_unchecked_review(self):
        here=Path(__file__).parent
        with tempfile.TemporaryDirectory() as t:
            d=Path(t);v=d/"source.mp4";r=d/"report.json";j=d/"evidence.json";h=d/"review.html"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=s=160x90:r=12","-t","18","-c:v","libx264",str(v)],check=True)
            cmd=[sys.executable,str(here/"confidence.py"),str(v),"--team","Home Club","--number","4",
                 "--evidence",str(j),"--out",str(r),"--review-html",str(h)]
            j.write_text(json.dumps({"schema":1,"sha256":"wrong","candidates":[case()]}))
            self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)
            self.assertFalse(r.exists())
            j.write_text(json.dumps({"schema":1,"sha256":g.fingerprint(v),"candidates":[case()]}))
            subprocess.run(cmd,check=True,capture_output=True)
            self.assertIn('"approved": false',h.read_text())
            self.assertIn('"candidate_for_review": 1',r.read_text())
            self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)

if __name__=="__main__":
    unittest.main()
