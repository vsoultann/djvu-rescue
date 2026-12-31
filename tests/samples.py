"""Make test files of each supported type, then 'encrypt' them the way STOP/Djvu does:
the first 5 bytes are kept, the next 150 KB are replaced by random bytes and the trailer
(256 random bytes, a 40-character ID and the marker) is appended."""
from __future__ import annotations

import io
import os
import random
import shutil
import struct
import subprocess
import zipfile

from djvu_rescue.core import ENCRYPTED, MARKER, PLAIN_HEAD

ID = "TESTabcdefghijklmnopqrstuvwxyz0123456789"


def encrypt(data: bytes, seed: int = 1) -> bytes:
    rnd = random.Random(seed)
    n = min(ENCRYPTED, max(0, len(data) - PLAIN_HEAD))
    noise = bytes(rnd.getrandbits(8) for _ in range(n))
    key = bytes(rnd.getrandbits(8) for _ in range(256))
    return data[:PLAIN_HEAD] + noise + data[PLAIN_HEAD + n :] + key + ID.encode() + MARKER


def noise_jpeg(w: int, h: int, seed: int, quality: int = 85) -> bytes:
    from PIL import Image

    rnd = random.Random(seed)
    im = Image.new("RGB", (w, h))
    im.putdata([(rnd.randrange(256), (x * 3) % 256, (y * 5) % 256) for y in range(h) for x in range(w)])
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality)
    return b.getvalue()


def make_pdf(object_streams: bool) -> bytes:
    """A 6-page PDF. Page 1 (its page object, content and picture) lies in the encrypted
    part; the other pages, the page tree and the catalogue come after it. The page size is
    only on the page tree root, so pages inherit it. With object_streams, the page objects,
    the page tree and the catalogue are packed in an object stream (PDF 1.5) and the file
    has a cross-reference stream instead of a table."""
    import zlib

    objs: dict[int, bytes] = {}
    order: list[int] = []
    kids = []
    font, pages, catalog = 3, 2, 1
    n = 4
    for p in range(6):
        img = noise_jpeg(300, 200, p)
        if p == 0:
            img += bytes(160_000)
        content = b"q 400 0 0 260 100 400 cm /Im Do Q BT /F 24 Tf 100 300 Td (Page %d) Tj ET" % (p + 1)
        page_obj, content_obj, img_obj = n, n + 1, n + 2
        objs[page_obj] = b"<< /Type /Page /Parent 2 0 R /Resources << /XObject << /Im %d 0 R >> /Font << /F 3 0 R >> >> /Contents %d 0 R >>" % (img_obj, content_obj)
        objs[content_obj] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
        objs[img_obj] = b"<< /Type /XObject /Subtype /Image /Width 300 /Height 200 /BitsPerComponent 8 /ColorSpace /DeviceRGB /Filter /DCTDecode /Length %d >>\nstream\n" % len(img) + img + b"\nendstream"
        order += [page_obj, content_obj, img_obj] if p == 0 else [content_obj, img_obj]
        kids.append(page_obj)
        n += 3
    objs[font] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objs[pages] = b"<< /Type /Pages /MediaBox [0 0 612 792] /Count 6 /Kids [%s] >>" % b" ".join(b"%d 0 R" % k for k in kids)
    objs[catalog] = b"<< /Type /Catalog /Pages 2 0 R >>"
    late = kids[1:] + [font, pages, catalog]  # objects written after the lost part
    out = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    offs: dict[int, int] = {}
    packed: dict[int, tuple[int, int]] = {}

    def put(k: int, body: bytes) -> None:
        offs[k] = len(out)
        out.extend(b"%d 0 obj\n" % k + body + b"\nendobj\n")

    for k in order:
        put(k, objs[k])
    if not object_streams:
        for k in late:
            put(k, objs[k])
        size = n
        x = len(out)
        out.extend(b"xref\n0 %d\n0000000000 65535 f \n" % size + b"".join(b"%010d 00000 n \n" % offs[k] for k in range(1, size)))
        out.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, x))
        return bytes(out)
    stm = n
    head, body = [], b""
    for i, k in enumerate(late):
        head.append(b"%d %d" % (k, len(body)))
        packed[k] = (stm, i)
        body += objs[k] + b"\n"
    first = b" ".join(head) + b"\n"
    data = zlib.compress(first + body)
    put(stm, b"<< /Type /ObjStm /N %d /First %d /Filter /FlateDecode /Length %d >>\nstream\n" % (len(late), len(first), len(data)) + data + b"\nendstream")
    xref_num = n + 1
    size = n + 2
    offs[xref_num] = len(out)
    rows = b""
    for k in range(size):
        if k in packed:
            rows += struct.pack(">BIH", 2, packed[k][0], packed[k][1])
        elif k in offs:
            rows += struct.pack(">BIH", 1, offs[k], 0)
        else:
            rows += struct.pack(">BIH", 0, 0, 65535 if k == 0 else 0)
    rows = zlib.compress(rows)
    out.extend(b"%d 0 obj\n<< /Type /XRef /Size %d /W [1 4 2] /Root 1 0 R /Filter /FlateDecode /Length %d >>\nstream\n" % (xref_num, size, len(rows)) + rows + b"\nendstream\nendobj\n")
    out.extend(b"startxref\n%d\n%%%%EOF\n" % offs[xref_num])
    return bytes(out)


def make_docx() -> bytes:
    """A Word file whose [Content_Types].xml and _rels/.rels are in the encrypted part."""
    b = io.BytesIO()
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("_rels/.rels", "<Relationships/>")
        z.writestr("word/media/padding.bin", os.urandom(170_000), compress_type=zipfile.ZIP_STORED)
        z.writestr("word/document.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body><w:p><w:r><w:t>Hello from the recovered document</w:t></w:r></w:p></w:body></w:document>')
        z.writestr("word/_rels/document.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>')
        z.writestr("docProps/core.xml", '<?xml version="1.0" encoding="UTF-8"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"/>')
    return b.getvalue()


def make_mp4(path: str) -> bytes | None:
    if not shutil.which("ffmpeg"):
        return None
    # noise keeps the bit rate realistic (about 3 MB), so the lost 150 KB is a small share
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=12:size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=duration=12", "-vf", "noise=alls=30:allf=t", "-c:v", "libx264", "-g", "25",
                    "-b:v", "2M", "-c:a", "aac", "-shortest", path], check=True)
    return open(path, "rb").read()


def make_mp3(path: str) -> bytes | None:
    if not shutil.which("ffmpeg"):
        return None
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=40", "-c:a", "libmp3lame", "-b:a", "128k", path], check=True)
    return open(path, "rb").read()


def make_raw_with_preview() -> bytes:
    """Stand-in for a camera RAW file: binary data with a big JPEG preview after 150 KB."""
    return b"II*\x00" + os.urandom(200_000) + noise_jpeg(640, 480, 9) + os.urandom(50_000)


def make_dxf(path: str) -> None:
    """A drawing with one of everything the DWG reader handles, after 6000 filler lines."""
    import ezdxf

    doc = ezdxf.new("R2000", setup=True)
    doc.layers.add("WALLS", color=1, linetype="DASHED")
    doc.layers.add("NOTES", color=5)
    msp = doc.modelspace()
    for i in range(6000):  # fills the first 150 KB of the DWG
        msp.add_line((i, 0), (i, 1), dxfattribs={"layer": "WALLS"})
    blk = doc.blocks.new("DOOR")
    blk.add_arc((0, 0), 1, 0, 90)
    blk.add_line((0, 0), (1, 0))
    blk.add_attdef("NUM", (0, -0.5), dxfattribs={"height": 0.2})
    ins = msp.add_blockref("DOOR", (100, 100), dxfattribs={"xscale": 2, "rotation": 30})
    ins.add_auto_attribs({"NUM": "D-17"})
    msp.add_circle((10, 10), 3, dxfattribs={"layer": "WALLS"})
    msp.add_arc((20, 10), 2, 10, 200, dxfattribs={"extrusion": (0, 0, -1)})
    msp.add_text("Room 1", height=0.5, dxfattribs={"layer": "NOTES", "rotation": 15}).set_placement((5, 5))
    msp.add_mtext("Line one\\PLine two", dxfattribs={"insert": (30, 30), "char_height": 0.4})
    msp.add_lwpolyline([(0, 0, 0, 0, 0.5), (10, 0, 0, 0, 0), (10, 10), (0, 10)], format="xyseb", close=True)
    msp.add_polyline2d([(0, 20), (5, 25), (10, 20)], close=False)
    msp.add_polyline3d([(0, 30, 0), (5, 35, 2), (10, 30, 4)])
    msp.add_ellipse((50, 50), (5, 0, 0), 0.5, 0, 3.14159)
    msp.add_spline([(0, 40), (5, 45), (10, 40), (15, 45)])
    msp.add_solid([(60, 0), (65, 0), (60, 5), (65, 5)])
    msp.add_3dface([(70, 0, 0), (75, 0, 0), (75, 5, 1), (70, 5, 1)])
    msp.add_point((80, 80))
    msp.add_xline((0, 0), (1, 1))
    h = msp.add_hatch(color=3)
    h.paths.add_polyline_path([(0, 50), (10, 50), (10, 60), (0, 60)], is_closed=True)
    h.set_pattern_fill("ANSI31", scale=0.5)
    s = msp.add_hatch(color=4)
    s.paths.add_polyline_path([(20, 50), (30, 50), (30, 60)], is_closed=True)
    msp.add_linear_dim(base=(0, -3), p1=(0, 0), p2=(10, 0)).render()
    msp.add_radius_dim(center=(10, 10), radius=3, angle=45).render()
    doc.saveas(path)


# everything except the filler lines (most of which are in the lost part) must come back
EXPECTED_DWG = {"CIRCLE": 1, "ARC": 1, "TEXT": 1, "MTEXT": 1, "LWPOLYLINE": 1, "POLYLINE": 2,
                "ELLIPSE": 1, "SPLINE": 1, "SOLID": 1, "3DFACE": 1, "POINT": 1, "XLINE": 1, "HATCH": 2,
                "DIMENSION": 2, "INSERT": 1}
