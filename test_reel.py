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

    def test_long_motion_is_capped_by_max_seconds(self):
        scores=[0.0]*400
        scores[40:220]=[3]*180  # a 45 s rally
        default=reel.propose(scores,100,18)
        short=reel.propose(scores,100,18,max_seconds=12)
        self.assertEqual(len(default),1)
        self.assertLessEqual(default[0]["end"]-default[0]["start"],34)
        self.assertLessEqual(short[0]["end"]-short[0]["start"],12)

    def test_damaged_review_files_give_clear_errors(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"fake.mp4"
            p.write_bytes(b"fake")
            source={"name":p.name,"bytes":4,"duration":20}
            for manifest,reason in [
                ([],"Unrecognized"),
                ({"version":2},"Unrecognized"),
                ({"version":1,"clips":[]},"source video details"),
                ({"version":1,"source":{"name":p.name,"bytes":"4","duration":20},"clips":[]},"source video details"),
                ({"version":1,"source":source,"clips":"abc"},"clip list"),
                ({"version":1,"source":source,"clips":[1,2]},"clip list"),
                ({"version":1,"source":source,"clips":[{"start":"0","end":5,"approved":True,"label":"Kill"}]},"Clip 1"),
                ({"version":1,"source":source,"clips":[{"start":0,"end":5,"approved":True,"label":"Ace"}]},"label"),
                ({"version":1,"source":source,
                  "clips":[{"start":True,"end":5,"approved":True,"label":"Kill"}]},"Clip 1"),
            ]:
                with self.subTest(reason=reason), self.assertRaisesRegex(ValueError,reason):
                    reel.approved_clips(manifest,p,20)
            bad=Path(d)/"review.json"
            bad.write_text("{not json")
            with self.assertRaisesRegex(ValueError,"not a valid review"):
                reel.load_review(str(bad))

    def test_reference_csv_reports_bad_line(self):
        with tempfile.TemporaryDirectory() as d:
            labels=Path(d)/"rallies.csv"
            labels.write_text("start,end\n0,5\n7,abc\n")
            with self.assertRaisesRegex(ValueError,"Line 3"):
                reel.read_reference_rallies(str(labels),60)
            labels.write_text("start,end\n0,5\n4,9\n")
            with self.assertRaisesRegex(ValueError,"overlap"):
                reel.read_reference_rallies(str(labels),60)
            labels.write_text("start,end\n0,5\n")
            self.assertEqual(reel.read_reference_rallies(str(labels),60),[(0.0,5.0)])

    def test_missing_ffmpeg_is_explained(self):
        with tempfile.TemporaryDirectory() as d:
            video=Path(d)/"match.mp4"
            video.write_bytes(b"fake")
            env={"PATH":d}
            result=subprocess.run([sys.executable,str(Path(reel.__file__).resolve()),"detect",str(video),
                                   "--out",str(Path(d)/"out")],capture_output=True,text=True,env=env)
            self.assertEqual(result.returncode,2)
            self.assertIn("Install FFmpeg",result.stderr)
            self.assertNotIn("Traceback",result.stderr)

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
            labels=root/"rallies.csv"
            labels.write_text("start,end\n6,9\n")
            stats=subprocess.run(tool+["benchmark",str(source),"--labels",str(labels)],check=True,capture_output=True,text=True)
            self.assertEqual(json.loads(stats.stdout)["references_with_80_percent_coverage"],1)
            self.assertGreaterEqual(len(data["clips"]),1)
            self.assertTrue(all(not c["approved"] for c in data["clips"]))
            data["clips"]=[
                dict(start=6,end=8,approved=True,label="Block",note="First"),
                dict(start=10,end=13,approved=False,label="Other",note="Skip"),
                dict(start=2,end=4,approved=True,label="Set / Assist",note="Second"),
            ]
            review=root/"review.json"
            review.write_text(json.dumps(data))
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
            self.assertIn('"max_reel": 175',html)

    def test_cli_errors_never_show_tracebacks(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            silent=root/"silent.mp4"
            subprocess.run(["ffmpeg","-nostdin","-v","error","-f","lavfi","-i","testsrc2=s=320x180:r=30:d=4",
                            "-c:v","libx264","-threads","2",str(silent)],check=True,capture_output=True)
            tool=[sys.executable,str(Path(reel.__file__).resolve())]
            for content in ["[]","{bad json","{\"version\":1,\"clips\":[]}"]:
                review=root/"review.json"
                review.write_text(content)
                result=subprocess.run(tool+["export",str(silent),"--review",str(review),"--out",str(root/"x.mp4")],
                                      capture_output=True,text=True)
                self.assertEqual(result.returncode,2,content)
                self.assertTrue(result.stderr.startswith("Error: "),result.stderr)
                self.assertNotIn("Traceback",result.stderr)
            seconds,_=reel.probe(silent)
            review=root/"review.json"
            review.write_text(json.dumps({"version":1,"source":{"name":silent.name,"bytes":silent.stat().st_size,
                "duration":seconds},"clips":[{"start":0,"end":2,"approved":True,"label":"Dig","note":""}]}))
            result=subprocess.run(tool+["export",str(silent),"--review",str(review),"--out",str(root/"s.mp4"),
                                        "--keep-audio"],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("no audio track",result.stderr)
            self.assertFalse(reel.probe(root/"s.mp4")[1])
            self.assertEqual([p.name for p in root.glob(".reel-*")],[])

if __name__=="__main__":
    unittest.main()
