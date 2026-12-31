"""End-to-end tests: build sample files, encrypt them like STOP/Djvu, recover them.

Run from the repository folder:  python -m unittest -v
Optional tools make more tests run: qpdf, ffmpeg/ffprobe, LibreDWG (dxf2dwg) and ezdxf/Pillow.
"""
from __future__ import annotations

import collections
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from djvu_rescue import app  # noqa: E402
from djvu_rescue.core import detect  # noqa: E402
from tests import samples  # noqa: E402


class Recovery(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.out = os.path.join(self.dir, "out")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_on(self, name: str, data: bytes):
        path = os.path.join(self.dir, name + ".ygvb")
        with open(path, "wb") as f:
            f.write(samples.encrypt(data))
        res, enc = app.process(path, self.out)
        return res, enc

    def test_detect_and_id(self):
        enc = detect(samples.encrypt(b"x" * 200_000), "a.pdf.ygvb")
        self.assertEqual(enc.original_name, "a.pdf")
        self.assertEqual(enc.personal_id, samples.ID)
        self.assertFalse(enc.offline_key)
        self.assertEqual(len(enc.data), 200_000)
        self.assertIsNone(detect(b"plain file", "a.pdf"))

    def test_small_file_is_reported(self):
        res, _ = self.run_on("small.docx", b"PK\x03\x04" + bytes(50_000))
        self.assertEqual(res.status, "failed")

    def check_pdf(self, object_streams: bool):
        res, _ = self.run_on("doc.pdf", samples.make_pdf(object_streams))
        self.assertEqual(res.status, "partial", res.message)
        self.assertIn("5 of 6 pages", res.message)
        out = res.outputs[0]
        if shutil.which("qpdf"):
            chk = subprocess.run(["qpdf", "--check", out], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
            n = subprocess.run(["qpdf", "--show-npages", out], capture_output=True, text=True).stdout.strip()
            self.assertEqual(n, "6")
        data = open(out, "rb").read()
        self.assertIn(b"This page was lost", data)
        self.assertEqual(data.count(b"/MediaBox [0 0 612 792]"), 6)  # inherited box copied to every page

    def test_pdf(self):
        self.check_pdf(False)

    def test_pdf_object_streams(self):
        self.check_pdf(True)

    def test_docx(self):
        res, _ = self.run_on("letter.docx", samples.make_docx())
        self.assertEqual(res.status, "partial", res.message)
        z = zipfile.ZipFile(res.outputs[0])
        self.assertIn("[Content_Types].xml", z.namelist())
        ct = z.read("[Content_Types].xml").decode()
        self.assertIn('PartName="/word/document.xml"', ct)
        self.assertIn(b"Hello from the recovered document", z.read("word/document.xml"))
        self.assertIn("word/document.xml", z.read("_rels/.rels").decode())
        self.assertIsNone(z.testzip())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_mp4(self):
        res, _ = self.run_on("clip.mp4", samples.make_mp4(os.path.join(self.dir, "src.mp4")))
        self.assertIn(res.status, ("partial", "recovered"), res.message)
        dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", res.outputs[0]],
                             capture_output=True, text=True).stdout.strip()
        self.assertAlmostEqual(float(dur), 12, delta=0.5)
        frames = subprocess.run(["ffprobe", "-v", "quiet", "-count_frames", "-select_streams", "v", "-show_entries",
                                 "stream=nb_read_frames", "-of", "csv=p=0", res.outputs[0]], capture_output=True, text=True).stdout
        self.assertGreater(int(frames.strip().strip(",")), 270)  # of 300; the lost start is under 10%

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_huge_file_path(self):
        """Files over 2 GB are memory-mapped instead of read; check that path with a small video."""
        old = app.IN_MEMORY_LIMIT
        app.IN_MEMORY_LIMIT = 0
        try:
            res, _ = self.run_on("clip.mp4", samples.make_mp4(os.path.join(self.dir, "src.mp4")))
            self.assertIn(res.status, ("partial", "recovered"), res.message)
            res2, _ = self.run_on("doc.pdf", samples.make_pdf(False))
            self.assertEqual(res2.status, "skipped")
        finally:
            app.IN_MEMORY_LIMIT = old
        dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", res.outputs[0]],
                             capture_output=True, text=True).stdout.strip()
        self.assertAlmostEqual(float(dur), 12, delta=0.5)

    @unittest.skipUnless(shutil.which("ffprobe"), "needs ffmpeg")
    def test_mp3(self):
        res, _ = self.run_on("song.mp3", samples.make_mp3(os.path.join(self.dir, "src.mp3")))
        self.assertEqual(res.status, "partial", res.message)
        dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", res.outputs[0]],
                             capture_output=True, text=True).stdout.strip()
        self.assertGreater(float(dur), 25)

    def test_pictures_inside(self):
        res, _ = self.run_on("photo.cr2", samples.make_raw_with_preview())
        self.assertEqual(res.status, "partial", res.message)
        pics = os.listdir(res.outputs[0])
        self.assertEqual(len(pics), 1)
        from PIL import Image

        self.assertEqual(Image.open(os.path.join(res.outputs[0], pics[0])).size, (640, 480))

    def test_text(self):
        text = "".join(f"line {i}, some,csv,values\n" for i in range(20_000)).encode()
        res, _ = self.run_on("table.csv", text)
        tail = open(res.outputs[0], "rb").read()
        self.assertTrue(tail.startswith(b"line "))
        self.assertTrue(text.endswith(tail))

    @unittest.skipUnless(shutil.which("dxf2dwg"), "needs LibreDWG's dxf2dwg to make a test drawing")
    def test_dwg(self):
        import ezdxf

        dxf = os.path.join(self.dir, "src.dxf")
        dwg = os.path.join(self.dir, "src.dwg")
        samples.make_dxf(dxf)
        subprocess.run(["dxf2dwg", "--as", "r2000", "-y", "-o", dwg, dxf], capture_output=True, check=True)
        res, _ = self.run_on("plan.dwg", open(dwg, "rb").read())
        self.assertEqual(res.status, "partial", res.message)
        out_dxf = [o for o in res.outputs if o.endswith(".dxf")][0]
        doc = ezdxf.readfile(out_dxf)
        got = collections.Counter(e.dxftype() for e in doc.modelspace())
        for t, n in samples.EXPECTED_DWG.items():
            self.assertGreaterEqual(got[t], n, f"{t}: {got}")
        self.assertGreater(got["LINE"], 1000)
        ins = doc.modelspace().query("INSERT")[0]
        self.assertEqual(ins.dxf.name, "DOOR")
        self.assertEqual(ins.get_attrib_text("NUM"), "D-17")
        self.assertEqual(len(doc.blocks.get("DOOR")), 3)
        arc = [a for a in doc.modelspace().query("ARC") if abs(a.dxf.radius - 2) < 1e-9][0]
        self.assertEqual(tuple(arc.dxf.extrusion), (0, 0, -1))
        # LibreDWG writes the layer table first, so it is in the lost part: the walls must
        # still share one stand-in layer, apart from other objects
        walls = {e.dxf.layer for e in doc.modelspace().query("LINE CIRCLE")}
        self.assertEqual(len(walls), 1)
        self.assertTrue(walls.pop().startswith("LOST-LAYER-"))

    def test_folder_walk_skips_plain_files(self):
        sub = os.path.join(self.dir, "in", "sub")
        os.makedirs(sub)
        open(os.path.join(sub, "a.txt.ygvb"), "wb").write(samples.encrypt(b"hello\n" * 40_000))
        open(os.path.join(sub, "_readme.txt"), "w").write("ransom note")
        jobs = app.collect([os.path.join(self.dir, "in")])
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0][1].endswith(os.path.join("Recovered files", "sub")))


if __name__ == "__main__":
    unittest.main()
