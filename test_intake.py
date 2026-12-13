import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import intake

VIDEO = "_zabcdefgh1"
HERE = Path(__file__).parent


class IntakeTests(unittest.TestCase):
    def test_exact_urls(self):
        for link in (f"https://youtu.be/{VIDEO}", f"https://www.youtube.com/live/{VIDEO}?is=id",
                     f"https://youtube.com/watch?v={VIDEO}&list=id"):
            self.assertEqual(intake.video_id(link), VIDEO)
        for bad in ("http://youtu.be/abc", f"https://youtube.com.evil/watch?v={VIDEO}",
                    f"https://a@youtube.com/watch?v={VIDEO}", f"https://youtu.be/{VIDEO}/extra",
                    f"https://youtube.com/watch?v={VIDEO}&v={VIDEO}"):
            with self.assertRaises(ValueError):
                intake.video_id(bad)

    def test_queue_wait_retry_dedupe_lease_and_finish(self):
        with tempfile.TemporaryDirectory() as root:
            db = intake.open_queue(Path(root))
            db2 = intake.open_queue(Path(root))
            with db, db2:
                intake.add(db, VIDEO)
                intake.add(db2, VIDEO)
                with patch("intake.process",side_effect=intake.Issue("processing")):
                    self.assertTrue(intake.one(db,Path(root),"fake",now=1000))
                    self.assertFalse(intake.one(db,Path(root),"fake",now=1599))
                with patch("intake.process",return_value="verified"):
                    self.assertTrue(intake.one(db2,Path(root),"fake",now=1600))
                self.assertFalse(intake.one(db,Path(root),"fake",now=10000))
                self.assertEqual(tuple(db.execute("SELECT state, tries FROM jobs").fetchone()),("ready",2))
                other = "12345678901"
                intake.add(db,other)
                self.assertEqual(intake.claim(db,1000),(other,1))
                self.assertIsNone(intake.claim(db2,1001))
                self.assertEqual(intake.claim(db2,1000+intake.LOCK_SECONDS),(other,2))
            db.close()
            db2.close()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"needs FFmpeg")
    def test_public_cli_entry_point_to_verified_private_review(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)
            source=p/"fixture.mp4"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=s=320x180:r=12",
                            "-t","8","-c:v","libx264",str(source)],check=True)
            downloader=p/"fake-dlp"
            downloader.write_text(f"""#!{sys.executable}
import sys, shutil
if '--dump-single-json' in sys.argv: print({json.dumps(json.dumps({"id":VIDEO,"live_status":"was_live","duration":8}))})
else: shutil.copyfile({str(source)!r}, sys.argv[sys.argv.index('-o')+1].replace('%(ext)s','mp4'))
""")
            downloader.chmod(0o700)
            dest=p/"queue"
            prefix=[sys.executable,str(HERE/"intake.py"),"--root",str(dest)]
            subprocess.run(prefix+["add","--authorized",f"https://youtube.com/live/{VIDEO}"],check=True,capture_output=True)
            subprocess.run(prefix+["worker","--yt-dlp",str(downloader)],check=True,capture_output=True)
            status=subprocess.check_output(prefix+["status"],text=True)
            self.assertIn(" ready ",status)
            bundle=dest/VIDEO/"result"
            self.assertTrue((bundle/"review"/"review.html").is_file())
            intake.verify_file(bundle/"match.mp4",8)
            with self.assertRaises(intake.Issue):
                intake.verify_file(bundle/"match.mp4",50)


if __name__ == "__main__":
    unittest.main()
