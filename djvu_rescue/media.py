"""Video (MP4/MOV/3GP/M4A) and MP3.

MP4: phones and cameras write the index ('moov') at the end of the file, so
it survives. Sample offsets in that index are absolute, so writing a new
'ftyp' box and an 'mdat' header over the lost start makes the file play
again; only the first second or so (the lost 150 KB) shows as damage.

MP3: frames are independent; the file is cut to the first good frame after
the lost part.
"""
from __future__ import annotations

import os
import struct

from .core import LOST_END, Encrypted, Result, write_range

MP4_EXT = {".mp4", ".m4v", ".mov", ".3gp", ".3g2", ".m4a", ".m4b", ".mqv", ".heic", ".avif"}
FTYP = {
    ".mov": (b"qt  ", 0x200, [b"qt  "]),
    ".mqv": (b"qt  ", 0x200, [b"qt  "]),
    ".m4a": (b"M4A ", 0, [b"M4A ", b"mp42", b"isom"]),
    ".m4b": (b"M4B ", 0, [b"M4B ", b"mp42", b"isom"]),
    ".3gp": (b"3gp4", 0, [b"isom", b"3gp4"]),
    ".3g2": (b"3g2a", 0, [b"isom", b"3g2a"]),
}
TOP = {b"moov", b"mdat", b"free", b"skip", b"udta", b"meta", b"wide", b"uuid", b"pnot", b"PICT", b"pdin", b"moof", b"mfra", b"sidx", b"styp", b"ftyp", b"junk"}


def _box_at(b: bytes, p: int) -> tuple[int, bytes] | None:
    if p + 8 > len(b):
        return None
    size, typ = struct.unpack(">I4s", b[p : p + 8])
    if size == 1:
        if p + 16 > len(b):
            return None
        size = struct.unpack(">Q", b[p + 8 : p + 16])[0]
    elif size == 0:
        size = len(b) - p
    if size < 8:
        return None
    return size, typ


def _chain_to_end(b: bytes, p: int) -> bool:
    for _ in range(64):
        if p == len(b):
            return True
        box = _box_at(b, p)
        if not box or box[1] not in TOP or p + box[0] > len(b):
            return False
        p += box[0]
    return False


def _chunk_offsets(moov: bytes) -> list[int]:
    offs: list[int] = []
    for tag, fmt, width in ((b"stco", ">I", 4), (b"co64", ">Q", 8)):
        i = 0
        while True:
            i = moov.find(tag, i)
            if i < 4:
                break
            try:
                n = struct.unpack(">I", moov[i + 8 : i + 12])[0]
                if n < 10_000_000 and i + 12 + n * width <= len(moov):
                    offs += [struct.unpack(fmt, moov[i + 12 + k * width : i + 12 + (k + 1) * width])[0] for k in range(n)]
            except struct.error:
                pass
            i += 4
    return offs


def recover_mp4(enc: Encrypted, out_path: str) -> Result:
    b = enc.data
    ext = os.path.splitext(enc.original_name)[1].lower()
    best = None
    i = len(b)
    while True:
        i = b.rfind(b"moov", LOST_END + 4, i)
        if i < 0:
            break
        start = i - 4
        box = _box_at(b, start)
        if box and start + box[0] <= len(b) and b[i + 8 : i + 12] in (b"mvhd", b"cmov", b"udta", b"trak", b"meta", b"iods", b"prfl") and _chain_to_end(b, start + box[0]):
            best = (start, box[0])
            break
    if not best:
        return Result("failed", "the video index ('moov') was at the start of the file and is lost; "
                      "a tool like 'untrunc' with a healthy video from the same phone/camera may still rebuild it")
    moov_start, moov_size = best
    offs = _chunk_offsets(b[moov_start : moov_start + moov_size])
    if not offs:
        return Result("failed", "the video index has no sample table")
    major, minor, compat = FTYP.get(ext, (b"isom", 0x200, [b"isom", b"iso2", b"avc1", b"mp41"]))
    ftyp_body = major + struct.pack(">I", minor) + b"".join(compat)
    ftyp = struct.pack(">I", 8 + len(ftyp_body)) + b"ftyp" + ftyp_body
    data_start = min(o for o in offs if o > 0) if any(o > 0 for o in offs) else 0
    mdat_size = moov_start - len(ftyp)
    if mdat_size < 2**32:
        mdat = struct.pack(">I", mdat_size) + b"mdat"
    else:
        mdat = struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", mdat_size)
    if data_start < len(ftyp) + len(mdat) or max(offs) > moov_start:
        return Result("failed", "the video's layout is not the usual one (data not between the start and the index)")
    head = ftyp + mdat
    with open(out_path, "wb") as f:
        f.write(head)
        write_range(f, b, len(head))
    lost_share = max(0.0, (LOST_END - data_start) / max(1, moov_start - data_start))
    return Result("partial" if lost_share > 0 else "recovered",
                  f"video rebuilt; the first {lost_share:.1%} of its data was encrypted, "
                  "so the start may show glitches or freeze until the next key frame", [out_path])


_BR = {
    (1, 1): [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
    (1, 2): [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
    (1, 3): [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
    (2, 1): [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
    (2, 2): [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
}
_SR = {1: [44100, 48000, 32000], 2: [22050, 24000, 16000], 25: [11025, 12000, 8000]}


def _mp3_frame(b: bytes, p: int) -> int:
    if p + 4 > len(b) or b[p] != 0xFF or (b[p + 1] & 0xE0) != 0xE0:
        return 0
    ver_bits = (b[p + 1] >> 3) & 3
    layer_bits = (b[p + 1] >> 1) & 3
    br_i = b[p + 2] >> 4
    sr_i = (b[p + 2] >> 2) & 3
    pad = (b[p + 2] >> 1) & 1
    if ver_bits == 1 or layer_bits == 0 or br_i in (0, 15) or sr_i == 3:
        return 0
    ver = {3: 1, 2: 2, 0: 25}[ver_bits]
    layer = 4 - layer_bits
    br = _BR[(1 if ver == 1 else 2, layer if ver == 1 else (1 if layer == 1 else 2))][br_i] * 1000
    sr = _SR[ver][sr_i]
    if layer == 1:
        return (12 * br // sr + pad) * 4
    if layer == 3 and ver != 1:
        return 72 * br // sr + pad
    return 144 * br // sr + pad


def recover_mp3(enc: Encrypted, out_path: str) -> Result:
    b = enc.data
    p = LOST_END
    end = min(len(b), LOST_END + 2_000_000)
    while p < end:
        p = b.find(b"\xff", p, end)
        if p < 0:
            break
        q, n = p, 0
        while n < 6:
            size = _mp3_frame(b, q)
            if size < 24:
                break
            q += size
            n += 1
        if n == 6:
            with open(out_path, "wb") as f:
                write_range(f, b, p)
            return Result("partial", "audio recovered; the first 150 KB (about the first 5-10 seconds) is missing", [out_path])
        p += 1
    return Result("failed", "no MP3 audio frames found after the encrypted part")
