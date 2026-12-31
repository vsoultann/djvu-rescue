"""Read the objects of an AutoCAD 2000 (AC1015) DWG whose start is lost.

The file header, the header variables and the classes section live at the
start of a DWG and are gone. What saves the drawing is the object map
(handle -> file offset) near the end of the file: every object it points to
after the lost 150 KB can be decoded on its own. Field layouts follow the
Open Design Specification for .dwg files, R2000 sections.
"""
from __future__ import annotations

import struct
from collections import defaultdict

from .core import LOST_END

SENTINEL2 = bytes.fromhex("D47B21CE28939FBF53244009123CAA01")

ENTITY_TYPES = set(range(1, 42)) | {43, 44, 45, 46, 47, 74, 77, 78}
TYPE_NAMES = {
    1: "TEXT", 2: "ATTRIB", 3: "ATTDEF", 4: "BLOCK", 5: "ENDBLK", 6: "SEQEND", 7: "INSERT", 8: "MINSERT",
    10: "VERTEX_2D", 11: "VERTEX_3D", 12: "VERTEX_MESH", 13: "VERTEX_PFACE", 14: "VERTEX_PFACE_FACE",
    15: "POLYLINE_2D", 16: "POLYLINE_3D", 17: "ARC", 18: "CIRCLE", 19: "LINE", 20: "DIMENSION_ORDINATE",
    21: "DIMENSION_LINEAR", 22: "DIMENSION_ALIGNED", 23: "DIMENSION_ANG3PT", 24: "DIMENSION_ANG2LN",
    25: "DIMENSION_RADIUS", 26: "DIMENSION_DIAMETER", 27: "POINT", 28: "3DFACE", 29: "POLYLINE_PFACE",
    30: "POLYLINE_MESH", 31: "SOLID", 32: "TRACE", 33: "SHAPE", 34: "VIEWPORT", 35: "ELLIPSE", 36: "SPLINE",
    37: "REGION", 38: "3DSOLID", 39: "BODY", 40: "RAY", 41: "XLINE", 43: "OLEFRAME", 44: "MTEXT", 45: "LEADER",
    46: "TOLERANCE", 47: "MLINE", 74: "OLE2FRAME", 77: "LWPOLYLINE", 78: "HATCH",
}


class Bits:
    """Bit reader for the DWG bit-coded types (BS, BL, BD, DD, H, ...)."""

    __slots__ = ("n", "L", "p")

    def __init__(self, b: bytes, p: int = 0):
        self.n = int.from_bytes(b, "big")
        self.L = len(b) * 8
        self.p = p

    def g(self, k: int) -> int:
        if self.p + k > self.L:
            raise EOFError
        v = (self.n >> (self.L - self.p - k)) & ((1 << k) - 1)
        self.p += k
        return v

    def by(self, k: int) -> bytes:
        return self.g(8 * k).to_bytes(k, "big") if k else b""

    def bit(self) -> int:
        return self.g(1)

    def rc(self) -> int:
        return self.g(8)

    def rs(self) -> int:
        return struct.unpack("<H", self.by(2))[0]

    def rl(self) -> int:
        return struct.unpack("<I", self.by(4))[0]

    def rd(self) -> float:
        return struct.unpack("<d", self.by(8))[0]

    def bs(self) -> int:
        t = self.g(2)
        return self.rs() if t == 0 else self.rc() if t == 1 else 0 if t == 2 else 256

    def bl(self) -> int:
        t = self.g(2)
        if t == 3:
            raise ValueError("bad BL")
        return self.rl() if t == 0 else self.rc() if t == 1 else 0

    def bd(self) -> float:
        t = self.g(2)
        if t == 3:
            raise ValueError("bad BD")
        return self.rd() if t == 0 else 1.0 if t == 1 else 0.0

    def dd(self, d: float) -> float:
        t = self.g(2)
        if t == 0:
            return d
        if t == 3:
            return self.rd()
        q = bytearray(struct.pack("<d", d))
        if t == 1:
            q[0:4] = self.by(4)
        else:
            q[4:6] = self.by(2)
            q[0:4] = self.by(4)
        return struct.unpack("<d", bytes(q))[0]

    def bd3(self):
        return (self.bd(), self.bd(), self.bd())

    def rd2(self):
        return (self.rd(), self.rd())

    def bt(self) -> float:
        return 0.0 if self.bit() else self.bd()

    def be(self):
        return (0.0, 0.0, 1.0) if self.bit() else self.bd3()

    def tv(self) -> bytes:
        return self.by(self.bs()).rstrip(b"\0")

    def h(self, ref: int = 0) -> int:
        code = self.g(4)
        cnt = self.g(4)
        v = int.from_bytes(self.by(cnt), "big")
        return {6: ref + 1, 8: ref - 1, 10: ref + v, 12: ref - v}.get(code, v)


def _mc(b: bytes, p: int, signed: bool):
    v = sh = 0
    while True:
        c = b[p]
        p += 1
        if signed and not c & 0x80:
            v |= (c & 0x3F) << sh
            return (-v if c & 0x40 else v), p
        v |= (c & 0x7F) << sh
        sh += 7
        if not c & 0x80:
            return v, p


def parse_map(w: bytes, p: int, limit: int) -> dict[int, int]:
    objs: dict[int, int] = {}
    while p + 2 <= limit:
        z = w[p] << 8 | w[p + 1]
        if z <= 2:
            break
        q = p + 2
        h = o = 0
        while q < p + z:
            a, q = _mc(w, q, False)
            c, q = _mc(w, q, True)
            h += a
            o += c
            objs[h] = o
        p += z + 2
    return objs


def find_object_map(w: bytes) -> dict[int, int] | None:
    # AutoCAD writes a second copy of the file header after the object map; other
    # programs may not, and then the map ends a little before the end of the file.
    s = w.rfind(SENTINEL2)
    window = 80
    if s < LOST_END:
        s, window = len(w), 600
    lo = max(LOST_END, s - 8_000_000)
    # Chains of sections [size BE16][data][crc16] that end in an empty section near that
    # anchor. Walk backwards so every position is tested once.
    count: dict[int, int] = {}
    for p in range(s - 2, max(lo, s - window) - 1, -1):
        if w[p] == 0 and w[p + 1] == 2:
            count[p] = 0
    for p in range(s - 4, lo - 1, -1):
        z = w[p] << 8 | w[p + 1]
        if 3 <= z <= 2040:
            c = count.get(p + z + 2)
            if c is not None:
                count[p] = c + 1
    if not count:
        return None
    best_n = max(count.values())
    cands = sorted((p for p, c in count.items() if c >= best_n - 2), key=lambda p: -count[p])
    best, best_score = None, -1
    for p in cands[:20]:
        try:
            objs = parse_map(w, p, s)
        except IndexError:
            continue
        if not objs:
            continue
        sample = [h for h, o in objs.items() if LOST_END <= o < s][:200]
        score = 0
        for h in sample:
            try:
                if object_handle(w, objs[h]) == h:
                    score += 1
            except Exception:
                pass
        if score > best_score:
            best, best_score = objs, score
    return best if best_score > 0 else None


def _object_bits(w: bytes, o: int) -> Bits:
    n = w[o] | w[o + 1] << 8
    q = o + 2
    if n & 0x8000:
        n = (n & 0x7FFF) | ((w[o + 2] | w[o + 3] << 8) << 15)
        q += 2
    return Bits(w[q : q + n])


def object_handle(w: bytes, o: int) -> int:
    r = _object_bits(w, o)
    r.bs()
    r.rl()
    return r.h()


class Obj(dict):
    """One decoded object: a dict of its fields."""

    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError:
            raise AttributeError(k) from None


def read_head(w: bytes, o: int, as_entity: bool | None = None):
    r = _object_bits(w, o)
    d = Obj(t=r.bs())
    d["bits"] = r.rl()
    d["h"] = r.h()
    while True:
        k = r.bs()
        if not k:
            break
        r.h()
        r.by(k)
    ent = d.t in ENTITY_TYPES if as_entity is None else as_entity
    d["entity"] = ent
    x = Bits(b"")
    x.n, x.L, x.p = r.n, r.L, d.bits
    h = d.h
    if ent:
        d["gfx"] = r.by(r.rl()) if r.bit() else b""
        d["mode"] = r.g(2)
        nr = r.bl()
        nolinks = r.bit()
        d["color"] = r.bs()
        d["lts"] = r.bd()
        lf = r.g(2)
        pf = r.g(2)
        d["inv"] = r.bs()
        d["lw"] = r.rc()
        d["owner"] = x.h(h) if d.mode == 0 else None
        for _ in range(nr):
            x.h(h)
        x.h(h)
        if nolinks:
            d["prev"], d["next"] = h - 1, h + 1
        else:
            d["prev"] = x.h(h)
            d["next"] = x.h(h)
        d["layer"] = x.h(h)
        d["lt"] = x.h(h) if lf == 3 else lf  # 0 bylayer, 1 byblock, 2 continuous
        if pf == 3:
            x.h(h)
    else:
        nr = r.bl()
        d["owner"] = x.h(h)
        for _ in range(nr):
            x.h(h)
        x.h(h)
    return d, r, x


def _text_common(d, r):
    f = r.rc()
    d["z"] = 0.0 if f & 1 else r.rd()
    d["ins"] = r.rd2()
    d["al"] = d.ins if f & 2 else (r.dd(d.ins[0]), r.dd(d.ins[1]))
    d["ext"] = r.be()
    d["th"] = r.bt()
    d["ob"] = 0.0 if f & 4 else r.rd()
    d["rot"] = 0.0 if f & 8 else r.rd()
    d["ht"] = r.rd()
    d["wf"] = 1.0 if f & 16 else r.rd()
    d["text"] = r.tv()
    d["gen"] = 0 if f & 32 else r.bs()
    d["ha"] = 0 if f & 64 else r.bs()
    d["va"] = 0 if f & 128 else r.bs()


def _dim_common(d, r):
    d["ext"] = r.bd3()
    d["tm"] = r.rd2()
    d["el"] = r.bd()
    r.rc()
    d["text"] = r.tv()
    d["trot"] = r.bd()
    r.bd()
    r.bd3()
    r.bd()
    r.bs()
    r.bs()
    r.bd()
    d["meas"] = r.bd()
    d["p12"] = r.rd2()


def _scales(r):
    k = r.g(2)
    if k == 3:
        return (1.0, 1.0, 1.0)
    if k == 1:
        return (1.0, r.dd(1.0), r.dd(1.0))
    a = r.rd()
    if k == 2:
        return (a, a, a)
    return (a, r.dd(a), r.dd(a))


DIMSTYLE_FIELDS = (
    "tv:dimpost tv:dimapost bd:dimscale bd:dimasz bd:dimexo bd:dimdli bd:dimexe bd:dimrnd bd:dimdle bd:dimtp bd:dimtm "
    "b:dimtol b:dimlim b:dimtih b:dimtoh b:dimse1 b:dimse2 bs:dimtad bs:dimzin bs:dimazin "
    "bd:dimtxt bd:dimcen bd:dimtsz bd:dimaltf bd:dimlfac bd:dimtvp bd:dimtfac bd:dimgap bd:dimaltrnd "
    "b:dimalt bs:dimaltd b:dimtofl b:dimsah b:dimtix b:dimsoxd bs:dimclrd bs:dimclre bs:dimclrt "
    "bs:dimadec bs:dimdec bs:dimtdec bs:dimaltu bs:dimalttd bs:dimaunit bs:dimfrac bs:dimlunit bs:dimdsep "
    "bs:dimtmove bs:dimjust b:dimsd1 b:dimsd2 bs:dimtolj bs:dimtzin bs:dimaltz bs:dimalttz b:dimupt "
    "bs:dimatfit bs:dimlwd bs:dimlwe"
).split()


def read_body(d, r, x):
    t = d.t
    h = d.h
    if t == 19:  # LINE
        z = r.bit()
        a = r.rd()
        b = r.dd(a)
        c = r.rd()
        e = r.dd(c)
        f = g = 0.0
        if not z:
            f = r.rd()
            g = r.dd(f)
        d.update(a=(a, c, f), b=(b, e, g))
        d["th"] = r.bt()
        d["ext"] = r.be()
    elif t in (17, 18):  # ARC, CIRCLE
        d["c"] = r.bd3()
        d["r"] = r.bd()
        d["th"] = r.bt()
        d["ext"] = r.be()
        if t == 17:
            d["sa"] = r.bd()
            d["ea"] = r.bd()
    elif t in (1, 2, 3):  # TEXT, ATTRIB, ATTDEF
        _text_common(d, r)
        if t in (2, 3):
            d["tag"] = r.tv()
            r.bs()
            d["aflags"] = r.rc()
            if t == 3:
                d["prompt"] = r.tv()
        d["style"] = x.h(h)
    elif t == 4:  # BLOCK
        d["name"] = r.tv()
    elif t in (7, 8):  # INSERT, MINSERT
        d["ins"] = r.bd3()
        d["s"] = _scales(r)
        d["rot"] = r.bd()
        d["ext"] = r.bd3()
        d["has_attribs"] = r.bit()
        if t == 8:
            d["cols"] = r.bs()
            d["rows"] = r.bs()
            d["colsp"] = r.bd()
            d["rowsp"] = r.bd()
        d["blk"] = x.h(h)
    elif t == 10:  # VERTEX_2D
        d["vf"] = r.rc()
        d["p"] = r.bd3()
        sw = r.bd()
        if sw < 0:
            d["sw"] = d["ew"] = abs(sw)
        else:
            d["sw"] = sw
            d["ew"] = r.bd()
        d["bulge"] = r.bd()
    elif t == 11:  # VERTEX_3D
        d["vf"] = r.rc()
        d["p"] = r.bd3()
    elif t == 15:  # POLYLINE_2D
        d["pf"] = r.bs()
        d["curve"] = r.bs()
        d["sw"] = r.bd()
        d["ew"] = r.bd()
        d["th"] = r.bt()
        d["el"] = r.bd()
        d["ext"] = r.be()
        d["first"] = x.h(h)
        d["last"] = x.h(h)
    elif t == 16:  # POLYLINE_3D
        r.rc()
        d["pf"] = r.rc()
        d["first"] = x.h(h)
        d["last"] = x.h(h)
    elif t == 27:  # POINT
        d["p"] = r.bd3()
    elif t in (31, 32):  # SOLID, TRACE
        d["th"] = r.bt()
        el = r.bd()
        d["pts"] = [(*r.rd2(), el) for _ in range(4)]
        d["ext"] = r.be()
    elif t == 28:  # 3DFACE
        nof = r.bit()
        zz = r.bit()
        x0 = r.rd()
        y0 = r.rd()
        z0 = 0.0 if zz else r.rd()
        pts = [(x0, y0, z0)]
        for _ in range(3):
            px, py, pz = pts[-1]
            pts.append((r.dd(px), r.dd(py), r.dd(pz)))
        d["pts"] = pts
        d["invis"] = 0 if nof else r.bs()
    elif t == 35:  # ELLIPSE
        d["c"] = r.bd3()
        d["major"] = r.bd3()
        d["ext"] = r.bd3()
        d["ratio"] = r.bd()
        d["sp"] = r.bd()
        d["ep"] = r.bd()
    elif t == 36:  # SPLINE
        sc = r.bl()
        d["deg"] = r.bl()
        d["scenario"] = sc
        if sc == 2:
            r.bd()
            d["bt"] = r.bd3()
            d["et"] = r.bd3()
            d["fit"] = [r.bd3() for _ in range(r.bl())]
        else:
            d["rational"] = r.bit()
            d["closed"] = r.bit()
            d["periodic"] = r.bit()
            r.bd()
            r.bd()
            nk = r.bl()
            nc = r.bl()
            wt = r.bit()
            d["knots"] = [r.bd() for _ in range(nk)]
            ctrl, weights = [], []
            for _ in range(nc):
                ctrl.append(r.bd3())
                if wt:
                    weights.append(r.bd())
            d["ctrl"] = ctrl
            d["weights"] = weights
    elif t in (40, 41):  # RAY, XLINE
        d["p"] = r.bd3()
        d["v"] = r.bd3()
    elif t == 44:  # MTEXT
        d["ins"] = r.bd3()
        d["ext"] = r.bd3()
        d["xd"] = r.bd3()
        d["w"] = r.bd()
        d["ht"] = r.bd()
        d["att"] = r.bs()
        d["dir"] = r.bs()
        r.bd()
        r.bd()
        d["text"] = r.tv()
        d["ls"] = r.bs()
        d["lf"] = r.bd()
        r.bit()
        d["style"] = x.h(h)
    elif t == 77:  # LWPOLYLINE
        f = r.bs()
        d["cw"] = r.bd() if f & 4 else 0.0
        d["el"] = r.bd() if f & 8 else 0.0
        d["th"] = r.bd() if f & 2 else 0.0
        d["ext"] = r.bd3() if f & 1 else (0.0, 0.0, 1.0)
        n = r.bl()
        nb = r.bl() if f & 16 else 0
        nw = r.bl() if f & 32 else 0
        pts = [r.rd2()] if n else []
        for _ in range(n - 1):
            pts.append((r.dd(pts[-1][0]), r.dd(pts[-1][1])))
        d["pts"] = pts
        d["bul"] = [r.bd() for _ in range(nb)] or [0.0] * n
        d["wid"] = [(r.bd(), r.bd()) for _ in range(nw)] or [(0.0, 0.0)] * n
        d["closed"] = bool(f & 512)
    elif t in (21, 22, 25, 26):  # DIMENSION linear / aligned / radius / diameter
        _dim_common(d, r)
        if t in (21, 22):
            d["p13"] = r.bd3()
            d["p14"] = r.bd3()
            d["p10"] = r.bd3()
            r.bd()
            d["rot"] = r.bd() if t == 21 else None
        else:
            d["p10"] = r.bd3()
            d["p15"] = r.bd3()
            r.bd()
        d["ds"] = x.h(h)
        d["blk"] = x.h(h)
    elif t == 78:  # HATCH
        d["el"] = r.bd()
        d["ext"] = r.bd3()
        d["name"] = r.tv()
        d["solid"] = r.bit()
        r.bit()
        paths = []
        pixel = 0
        for _ in range(r.bl()):
            f = r.bl()
            pixel |= f & 4
            if f & 2:
                hb = r.bit()
                c = r.bit()
                pts = [r.rd2() + ((r.bd(),) if hb else (0.0,)) for _ in range(r.bl())]
                paths.append((f, "p", c, pts))
            else:
                segs = []
                for _ in range(r.bl()):
                    k = r.rc()
                    if k == 1:
                        segs.append((1, r.rd2(), r.rd2()))
                    elif k == 2:
                        segs.append((2, r.rd2(), r.bd(), r.bd(), r.bd(), r.bit()))
                    elif k == 3:
                        segs.append((3, r.rd2(), r.rd2(), r.bd(), r.bd(), r.bd(), r.bit()))
                    elif k == 4:
                        dg = r.bl()
                        ra = r.bit()
                        r.bit()
                        nk = r.bl()
                        nc = r.bl()
                        knots = [r.bd() for _ in range(nk)]
                        cps = [(r.rd2(), r.bd() if ra else 1.0) for _ in range(nc)]
                        segs.append((4, dg, knots, cps, ra))
                    else:
                        raise ValueError("bad hatch edge")
                paths.append((f, "e", 1, segs))
            r.bl()  # boundary object handles count (handles are in the handle stream)
        d["paths"] = paths
        d["hs"] = r.bs()
        r.bs()
        if not d.solid:
            d["ang"] = r.bd()
            d["sc"] = r.bd()
            d["dbl"] = r.bit()
            defs = []
            for _ in range(r.bs()):
                a = r.bd()
                base = (r.bd(), r.bd())
                off = (r.bd(), r.bd())
                dashes = [r.bd() for _ in range(r.bs())]
                defs.append((a, base, off, dashes))
            d["defs"] = defs
        if pixel:
            r.bd()
    # --- table entries ---
    elif t == 49:  # BLOCK_HEADER
        d["name"] = r.tv()
        r.bit()
        r.bs()
        r.bit()
        d["anon"] = r.bit()
        r.bit()
        d["xref"] = r.bit()
        d["overlay"] = r.bit()
        r.bit()
        d["base"] = r.bd3()
        x.h(h)
        d["bent"] = x.h(h)
        if not (d.xref or d.overlay):
            d["first"] = x.h(h)
            d["last"] = x.h(h)
    elif t == 51:  # LAYER
        d["name"] = r.tv()
        r.bit()
        r.bs()
        r.bit()
        d["fl"] = r.bs()
        d["color"] = r.bs()
        x.h(h)
        x.h(h)
        d["lt"] = x.h(h)
    elif t == 53:  # STYLE
        d["name"] = r.tv()
        r.bit()
        r.bs()
        r.bit()
        d["vertical"] = r.bit()
        d["shape"] = r.bit()
        d["ht"] = r.bd()
        d["wf"] = r.bd()
        d["ob"] = r.bd()
        d["gen"] = r.rc()
        r.bd()
        d["font"] = r.tv()
        d["bigfont"] = r.tv()
    elif t == 57:  # LTYPE
        d["name"] = r.tv()
        r.bit()
        r.bs()
        r.bit()
        d["desc"] = r.tv()
        d["plen"] = r.bd()
        r.rc()
        dashes = []
        for _ in range(r.rc()):
            ln = r.bd()
            r.bs()
            r.rd()
            r.rd()
            r.bd()
            r.bd()
            sf = r.bs()
            dashes.append((ln, sf))
        d["dashes"] = dashes
    elif t == 69:  # DIMSTYLE
        d["name"] = r.tv()
        r.bit()
        r.bs()
        r.bit()
        vals = {}
        for f in DIMSTYLE_FIELDS:
            kind, name = f.split(":")
            vals[name] = {"tv": r.tv, "bd": r.bd, "bs": r.bs, "b": r.bit}[kind]()
        d["vals"] = vals
        x.h(h)
        d["txsty"] = x.h(h)
        d["ldrblk"] = x.h(h)
        d["dimblk"] = x.h(h)
        d["dimblk1"] = x.h(h)
        d["dimblk2"] = x.h(h)
    elif t in (67, 72):  # APPID, GROUP
        d["name"] = r.tv()
    return d


def read_all(w: bytes, objs: dict[int, int]):
    """Decode every object the map points to after the lost part."""
    out: dict[int, Obj] = {}
    failed: dict[str, int] = defaultdict(int)
    unknown_entities = []
    for h, o in objs.items():
        if o < LOST_END or o >= len(w) - 4:
            continue
        if _peek_type(w, o) >= 500:  # a custom class: entity or not is decided below
            unknown_entities.append((h, o))
            continue
        try:
            d, r, x = read_head(w, o)
            if d.h != h:
                failed["wrong handle"] += 1
                continue
            read_body(d, r, x)
            out[h] = d
        except Exception:
            failed[TYPE_NAMES.get(_peek_type(w, o), "object")] += 1
    layers = {h for h, d in out.items() if d.t == 51}
    for h, o in unknown_entities:  # custom classes: keep those that look like entities
        try:
            d, r, x = read_head(w, o, as_entity=True)
            if d.h == h and d.layer in layers and d.mode in (0, 1, 2):
                out[h] = d
        except Exception:
            pass
    return out, dict(failed)


def _peek_type(w: bytes, o: int) -> int:
    try:
        return _object_bits(w, o).bs()
    except Exception:
        return -1
