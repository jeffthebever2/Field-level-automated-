import copy
import unittest
import video_verify as v

class TrackTest(unittest.TestCase):
    def run_track(self, rows, anchor=(2,600,300), corridor=(160,130,1130,650)):
        return [r["decision"] for r in v.track(rows,1280,720,anchor,corridor)["rows"]]

    def test_short_normal_flight_and_wrong_court_then_no_reacquire(self):
        q=[[1.96,598,300],[2,600,300],[2.04,620,305],[2.08,640,312],
           [2.12,115,340],[2.16,660,320],[2.20,690,320]]
        self.assertEqual(self.run_track(q), ["anchored","provisional","provisional","provisional",
                                             "wrong_court_or_outside_corridor","needs_new_anchor","needs_new_anchor"])

    def test_implausible_jump_inside_court_cannot_bridge(self):
        self.assertEqual(self.run_track([[2,600,300],[2.04,615,300],[2.08,1050,300]]),
                         ["anchored","provisional","geometric_jump"])

    def test_missing_frames_or_bad_anchor_abstain(self):
        self.assertEqual(self.run_track([[2,600,300],[2.04,None,None],[2.25,650,300]]),
                         ["anchored","missing","gap"])
        self.assertEqual(self.run_track([[2,800,300],[2.08,900,300]]),
                         ["no_anchor_yet","anchor_not_found"])
        with self.assertRaises(ValueError):
            self.run_track([[2,600,300],[2,700,300]])

class ReleaseCheck(unittest.TestCase):
    def sample(self,i):
        rows=[]
        for j in range(24):
            positive=j<8
            rows.append({"id":str(j),"truth":"target_play" if positive else "not_target_play",
                         "decision":"candidate_for_review" if positive else "hold",
                         "cases":[] if positive else [v.HARD_CASES[(j-8)%len(v.HARD_CASES)]],
                         "start":j*15,"end":j*15+10,"watched":True})
        return {"source_sha256":str(i)*64,"split":"holdout","examples":rows}

    def test_single_real_negative_is_not_ready(self):
        w=self.sample(1); w["examples"]=w["examples"][-1:]
        r=v.readiness([w])
        self.assertFalse(r["review_only_ready_for_pilot"])
        self.assertIsNone(r["recall"])
        self.assertEqual(r["publishing"],"disabled")

    def test_pilot_and_fail_closed(self):
        ws=[self.sample(i) for i in [1,2,3]]
        self.assertTrue(v.readiness(ws)["review_only_ready_for_pilot"])
        false=copy.deepcopy(ws)
        false[0]["examples"][-1]["decision"]="candidate_for_review"
        self.assertIn("known_negative_was_promoted",v.readiness(false)["blockers"])
        unknown=copy.deepcopy(ws)
        unknown[0]["examples"][0]["truth"]="unknown"
        self.assertIn("unverified_play_was_promoted",v.readiness(unknown)["blockers"])
        with self.assertRaises(ValueError):
            v.readiness([ws[0],ws[0]])
        ws[0]["examples"][0]["watched"]=False
        with self.assertRaises(ValueError):
            v.readiness(ws)

if __name__=="__main__": unittest.main()
