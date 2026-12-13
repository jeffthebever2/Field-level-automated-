import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import playback


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg")
class PlaybackTest(unittest.TestCase):
    def test_full_match_discontinuous_candidates_become_separate_clips(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "match.mp4"
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=s=320x180:r=12",
                            "-t","9","-c:v","libx264",str(video)],check=True)
            duration, _ = playback.probe(video)
            manifest = {"version": 1, "source": {"name":video.name,
                "bytes":video.stat().st_size,"duration":duration},
                "clips":[{"start":.5,"end":2.5},{"start":6,"end":8}]}
            review = root / "review.html"
            review.write_text('<script id="manifest" type="application/json">'+
                              json.dumps(manifest)+'</script>',encoding="utf-8")
            out = root / "watch"
            playback.build(video,review,out)
            page = (out/"watch.html").read_text(encoding="utf-8")
            self.assertEqual(page.count('data-clip="'),2)
            self.assertIn('src="clip-01.mp4"',page)
            for i in range(1,3):
                clip = out/f"clip-{i:02}.mp4"
                self.assertAlmostEqual(playback.probe(clip)[0],2,delta=.15)
                subprocess.run(["ffmpeg","-v","error","-xerror","-i",str(clip),"-f","null","-"],check=True)
            with self.assertRaisesRegex(ValueError,"existing copy"):
                playback.build(video,review,out)
            manifest["source"]["bytes"] += 1
            review.write_text('<script id="manifest" type="application/json">'+
                              json.dumps(manifest)+'</script>',encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"does not match"):
                playback.build(video,review,root/"wrong")
