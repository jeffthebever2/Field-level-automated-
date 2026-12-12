import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import reel

class DetectionTest(unittest.TestCase):
    def test_quiet_suggests_nothing(self):
        self.assertEqual(reel.propose([0]*120,30,18),[])

    def test_two_motion_bursts_are_separate_and_unapproved(self):
        signals=[0.0]*240
        for a,b in [(46,53),(156,163)]:
            signals[a:b]=[3]*(b-a)
        results=reel.propose(signals,60,18)
        self.assertEqual(len(results),2)
        self.assertTrue(all(not c["approved"] for c in results))
        self.assertLess(results[0]["end"],results[1]["start"])

    def test_short_peak_ignored_and_pause_bridged(self):
        scores=[0.0]*240
        scores[12]=20
        scores[80:88]=[2]*8
        scores[92:104]=[3]*12
        clips=reel.propose(scores,60,12)
        self.assertEqual(len(clips),1)
        self.assertLessEqual(clips[0]["start"],20)
        self.assertGreaterEqual(clips[0]["end"],26)

    def test_benchmark_requires_whole_window_not_just_overlap(self):
        out=reel.compare_ranges([dict(start=9,end=20),dict(start=27,end=29)],[(10,20),(25,35)])
        self.assertEqual(out["references_with_80_percent_coverage"],1)
        self.assertEqual(out["suggestions_without_labeled_match"],1)
        self.assertEqual([r["coverage"] for r in out["rallies"]],[1,.2])

    def test_benchmark_counts_bundled_rallies_and_outside_time(self):
        out=reel.compare_ranges([dict(start=0,end=30)],[(3,7),(13,17),(23,27)])
        self.assertEqual(out["references_with_80_percent_coverage"],3)
        self.assertEqual(out["seconds_outside_labeled_rallies"],18)
        self.assertEqual(out["suggestions_covering_multiple_labeled_rallies"],1)
        self.assertEqual(out["review_seconds"],30)

    def test_rejects_no_approvals_wrong_source_overlap_and_over_budget(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"fake.mp4"
            p.write_bytes(b"fake")
            m={"version":1,"source":{"name":p.name,"bytes":4,"duration":200},"clips":[]}
            for clips,reason in [
                ([], "Approve"),
                ([{"start":0,"end":12,"approved":True,"label":"Block"},
                  {"start":11,"end":20,"approved":True,"label":"Kill"}],"overlap"),
                ([{"start":i,"end":i+38,"approved":True,"label":"Other"} for i in range(0,190,38)],"175"),
            ]:
                m["clips"]=clips
                with self.assertRaisesRegex(ValueError,reason):
                    reel.approved_clips(m,p,200)
            with self.assertRaisesRegex(ValueError,"exact"):
                reel.approved_clips(m,p,201)

@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"needs ffmpeg")
class EndToEnd(unittest.TestCase):
    def test_detect_review_export_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            source=root/"match.mp4"
            cmd=["ffmpeg","-nostdin","-v","error",
                 "-f","lavfi","-i","color=black:s=320x180:r=30:d=6",
                 "-f","lavfi","-i","testsrc2=s=320x180:r=30:d=3",
                 "-f","lavfi","-i","color=black:s=320x180:r=30:d=10",
                 "-f","lavfi","-i","sine=frequency=440:sample_rate=48000:duration=19",
                 "-filter_complex","[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
                 "-map","[v]","-map","3:a","-c:v","libx264","-threads","2","-c:a","aac",str(source)]
            subprocess.run(cmd,check=True,capture_output=True)
            tool=[sys.executable,str(Path(reel.__file__).resolve())]
            directory=root/"output"
            subprocess.run(tool+["detect",str(source),"--out",str(directory)],check=True,capture_output=True)
            html=(directory/"review.html").read_text()
            data=json.loads(re.search(r'<script id="manifest" type="application/json">(.*?)</script>',html).group(1))
            self.assertEqual(data["source"]["bytes"],source.stat().st_size)
            labels=root/"rallies.csv"; labels.write_text("start,end\n6,9\n")
            stats=subprocess.run(tool+["benchmark",str(source),"--labels",str(labels)],check=True,capture_output=True,text=True)
            self.assertEqual(json.loads(stats.stdout)["references_with_80_percent_coverage"],1)
            self.assertGreaterEqual(len(data["clips"]),1)
            self.assertTrue(all(not c["approved"] for c in data["clips"]))
            data["clips"]=[
                dict(start=6,end=8,approved=True,label="Block",note="First"),
                dict(start=10,end=13,approved=False,label="Other",note="Skip"),
                dict(start=2,end=4,approved=True,label="Set / Assist",note="Second"),
            ]
            review=root/"review.json"; review.write_text(json.dumps(data))
            output=root/"share.mp4"
            export_cmd=tool+["export",str(source),"--review",str(review),"--out",str(output)]
            subprocess.run(export_cmd,check=True,capture_output=True)
            seconds,audio=reel.probe(output)
            self.assertAlmostEqual(seconds,4,delta=.15)
            self.assertFalse(audio)
            notes=output.with_suffix(".txt").read_text()
            self.assertLess(notes.index("Block"),notes.index("Set / Assist"))
            self.assertNotIn("Skip",notes)
            self.assertNotEqual(subprocess.run(export_cmd,capture_output=True).returncode,0)
            self.assertNotEqual(subprocess.run(tool+["detect",str(source),"--out",str(directory)],capture_output=True).returncode,0)
            audible=root/"audible.mp4"
            subprocess.run(export_cmd[:-1]+[str(audible),"--keep-audio"],check=True,capture_output=True)
            self.assertTrue(reel.probe(audible)[1])

if __name__=="__main__":
    unittest.main()
