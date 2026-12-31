"""Last resort for other file types.

* Pictures stored inside the file (camera RAW previews, pictures in PSD,
  CAD or other documents) are cut out as separate JPEG/PNG files.
* Text files (txt, csv, html, code ...) keep everything after the lost part.
"""
from __future__ import annotations

import io
import os
import struct
import zlib

from .core import LOST_END, Encrypted, Result

MIN_PICTURE = 8 * 1024
TEXT_EXT = {".txt", ".csv", ".tsv", ".log", ".html", ".htm", ".xml", ".json", ".md", ".ini", ".cfg", ".conf", ".sql",
            ".py", ".js", ".ts", ".css", ".java", ".c", ".cpp", ".h", ".cs", ".php", ".rb", ".go", ".rs", ".sh",
            ".bat", ".ps1", ".yaml", ".yml", ".svg", ".rtf", ".tex", ".srt", ".vcf", ".ics", ".eml", ".dxf"}


def _jpeg_end(b: bytes, p: int) -> int:
    """End of the JPEG that starts at p (FF D8), or -1."""
    i = p + 2
    n = len(b)
    while i + 4 <= n:
        if b[i] != 0xFF:
            return -1
        m = b[i + 1]
        if m == 0xFF:
            i += 1
            continue
        if m == 0xD9:
            return i + 2
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            i += 2
            continue
        seg = struct.unpack(">H", b[i + 2 : i + 4])[0]
        if seg < 2:
            return -1
        i += 2 + seg
        if m == 0xDA:  # entropy-coded data up to the next real marker
            while True:
                i = b.find(b"\xff", i)
                if i < 0 or i + 1 >= n:
                    return -1
                nx = b[i + 1]
                if nx == 0x00 or 0xD0 <= nx <= 0xD7 or nx == 0xFF:
                    i += 1 if nx == 0xFF else 2
                    continue
                break
    return -1


def _png_end(b: bytes, p: int) -> int:
    i = p + 8
    n = len(b)
    while i + 12 <= n:
        size, typ = struct.unpack(">I4s", b[i : i + 8])
        if size > n - i or not typ.isalpha():
            return -1
        if zlib.crc32(b[i + 4 : i + 8 + size]) != struct.unpack(">I", b[i + 8 + size : i + 12 + size])[0]:
            return -1
        i += 12 + size
        if typ == b"IEND":
            return i
    return -1


def _decodes(data: bytes) -> bool:
    try:
        from PIL import Image
    except ImportError:
        return True
    try:
        im = Image.open(io.BytesIO(data))
        im.draft("RGB", (256, 256))
        im.load()
        return im.width >= 32 and im.height >= 32
    except Exception:
        return False


def pictures(b: bytes) -> list[tuple[str, bytes]]:
    found = []
    taken_until = LOST_END
    starts = []
    for sig, kind in ((b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png")):
        i = LOST_END
        while True:
            i = b.find(sig, i)
            if i < 0:
                break
            starts.append((i, kind))
            i += 3
    for p, kind in sorted(starts):
        if p < taken_until:
            continue  # a thumbnail inside a picture already cut out
        e = _jpeg_end(b, p) if kind == "jpg" else _png_end(b, p)
        if e < 0 or e - p < MIN_PICTURE:
            continue
        data = b[p:e]
        if _decodes(data):
            found.append((kind, data))
            taken_until = e
    return found


def recover(enc: Encrypted, out_path: str) -> Result:
    ext = os.path.splitext(enc.original_name)[1].lower()
    tail = enc.data[LOST_END:]
    if ext in TEXT_EXT:
        nl = tail.find(b"\n")
        text = tail[nl + 1 :] if 0 <= nl < 4096 else tail
        base, e = os.path.splitext(out_path)
        path = f"{base} (end part){e}"
        with open(path, "wb") as f:
            f.write(text)
        return Result("partial", "text after the first 150 KB recovered; the beginning is lost", [path])

    pics = pictures(enc.data)
    if not pics:
        return Result("failed", f"no way to rebuild {ext or 'this'} files without the lost start, and no pictures were found inside it")
    folder = os.path.splitext(out_path)[0] + " (pictures found inside)"
    os.makedirs(folder, exist_ok=True)
    for k, (kind, data) in enumerate(pics, 1):
        with open(os.path.join(folder, f"picture {k:03d}.{kind}"), "wb") as f:
            f.write(data)
    return Result("partial", f"the file itself cannot be rebuilt, but {len(pics)} picture(s) inside it were saved", [folder])
