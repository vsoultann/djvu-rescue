"""Rebuild an AutoCAD 2000 drawing (DWG) as DXF, and as DWG when LibreDWG's
dxf2dwg is available (it is bundled in the Windows release)."""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict

from .core import LOST_END, Encrypted, Result
from .dwgread import TYPE_NAMES, find_object_map, read_all

LINEWEIGHTS = [0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80, 90, 100, 106, 120, 140, 158, 200, 211]
ACAD_ARROWS = {"CLOSEDBLANK", "CLOSED", "DOT", "ARCHTICK", "OBLIQUE", "OPEN", "ORIGIN", "ORIGIN2", "OPEN90",
               "OPEN30", "DOTSMALL", "DOTBLANK", "SMALL", "BOXBLANK", "BOXFILLED", "DATUMBLANK", "DATUMFILLED",
               "INTEGRAL", "NONE"}
MISSING_LAYER = "RECOVERY_MISSING"


def _lw(i: int) -> int:
    if i < len(LINEWEIGHTS):
        return LINEWEIGHTS[i]
    return {29: -1, 30: -2, 31: -3}.get(i, -1)


def guess_codepage(strings: list[bytes]) -> str:
    """Strings in an R2000 DWG are in the drawing's ANSI code page, which was stored in
    the (lost) header. Latin text decodes the same in most of them; Arabic and Cyrillic
    are told apart by their most common letters."""
    hi = Counter()
    runs = 0
    for s in strings:
        run = 0
        for c in s:
            if c >= 0x80:
                hi[c] += 1
                run += 1
                if run == 3:
                    runs += 1
            else:
                run = 0
    if runs < 3:
        return "cp1252"
    arabic = hi[0xC7] + hi[0xE1] + hi[0xE3] + hi[0xE6] + hi[0xED] + hi[0xD1]
    cyrillic = hi[0xEE] + hi[0xE5] + hi[0xE0] + hi[0xE8] + hi[0xF2] + hi[0xF1]
    greek = hi[0xE1] + hi[0xE9] + hi[0xEF] + hi[0xF4] + hi[0xE5]
    return max((arabic, "cp1256"), (cyrillic, "cp1251"), (greek * 0.8, "cp1253"))[1]


CODEPAGE_NAMES = {"cp1252": "ANSI_1252", "cp1256": "ANSI_1256", "cp1251": "ANSI_1251", "cp1253": "ANSI_1253"}


def _find_dxf2dwg() -> str | None:
    names = ["dxf2dwg.exe", "dxf2dwg"]
    dirs = [os.path.join(getattr(sys, "_MEIPASS", ""), "libredwg"), os.path.dirname(sys.executable),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "libredwg")]
    for d in dirs:
        for n in names:
            p = os.path.join(d, n)
            if d and os.path.isfile(p):
                return p
    return shutil.which("dxf2dwg")


def build_dxf(enc: Encrypted, w: bytes):
    import ezdxf
    from ezdxf.math import Vec2, Vec3

    objs = find_object_map(w)
    if not objs:
        return None, "the drawing's object map was not found (only AutoCAD 2000/LT 2000 format drawings, AC1015, are supported so far)"
    A, failed = read_all(w, objs)
    if not any(d.get("entity") for d in A.values()):
        return None, "no drawing objects survived"

    strings = [d[k] for d in A.values() for k in ("text", "name", "tag", "prompt") if isinstance(d.get(k), bytes)]
    cp = guess_codepage(strings)

    def s(b: bytes) -> str:
        return b.decode(cp, "replace")

    doc = ezdxf.new("R2000", setup=False)
    doc.encoding = cp
    doc.header["$DWGCODEPAGE"] = CODEPAGE_NAMES[cp]
    msp = doc.modelspace()
    psp = doc.paperspace()
    stats = Counter()
    skipped = Counter()

    # --- tables ---
    LT = {}
    for h, d in A.items():
        if d.t == 57:
            name = s(d.name)
            LT[h] = name
            if name.upper() in ("BYLAYER", "BYBLOCK", "CONTINUOUS") or name in doc.linetypes:
                continue
            dashes = [ln for ln, sf in d.dashes]
            try:
                if dashes and not any(sf for _, sf in d.dashes):
                    doc.linetypes.add(name, [d.plen or sum(abs(x) for x in dashes), *dashes], description=s(d.desc))
                else:
                    doc.linetypes.add(name, [0.0], description=s(d.desc))
            except Exception:
                LT[h] = "Continuous"
    LN = {}
    for h, d in A.items():
        if d.t == 51:
            name = s(d.name) or "0"
            LN[h] = name
            layer = doc.layers.get(name) if name in doc.layers else doc.layers.add(name)
            c = d.color - 65536 if d.color > 32767 else d.color
            layer.dxf.color = abs(c) if 0 < abs(c) < 257 else 7
            if c < 0:
                layer.off()
            if d.fl & 1:
                layer.freeze()
            if d.fl & 8:
                layer.lock()
            layer.dxf.lineweight = _lw((d.fl & 0x3E0) >> 5)
            lt = LT.get(d.lt)
            if lt and lt in doc.linetypes:
                layer.dxf.linetype = lt
    ST = {}
    for h, d in A.items():
        if d.t == 53:
            name = s(d.name)
            if not name:
                continue
            ST[h] = name
            st = doc.styles.get(name) if name in doc.styles else doc.styles.add(name, font=s(d.font) or "txt")
            st.dxf.font = s(d.font) or "txt"
            if d.bigfont:
                st.dxf.bigfont = s(d.bigfont)
            st.dxf.width = d.wf or 1.0
            st.dxf.oblique = math.degrees(d.ob)
            st.dxf.height = d.ht
            st.dxf.flags = (1 if d.shape else 0) | (4 if d.vertical else 0)

    # --- block names ---
    BN = {}  # block-header handle -> block name in the new drawing
    raw_names = {}
    for h, d in A.items():
        if d.t == 49:
            raw_names[h] = s(d.name)
    for d in A.values():
        if d.t == 4 and d.mode == 0 and d.owner and d.owner not in raw_names:
            raw_names[d.owner] = s(d.name)
    special = {}
    for h, name in raw_names.items():
        up = name.upper()
        if up.startswith("*MODEL_SPACE"):
            special[h] = "msp"
        elif up.startswith("*PAPER_SPACE"):
            special[h] = "psp" if up == "*PAPER_SPACE" else "other_layout"
        elif up.startswith("*U"):
            BN[h] = doc.blocks.new_anonymous_block("U").name
        elif up.startswith("*"):
            special[h] = "anon"  # dimension (*D), hatch (*X) blocks: rebuilt from their entities
        elif name and name not in doc.blocks:
            blk = doc.blocks.new(name)
            hd = A.get(h)
            if hd is not None and hd.t == 49:
                blk.block.dxf.base_point = hd.base
            BN[h] = name

    # --- dimension styles ---
    DS = {}
    for h, d in A.items():
        if d.t != 69:
            continue
        name = s(d.name)
        if not name:
            continue
        ds = doc.dimstyles.get(name) if name in doc.dimstyles else doc.dimstyles.new(name)
        for k, v in d.vals.items():
            if isinstance(v, bytes):
                v = s(v)
            try:
                ds.dxf.set(k, v)
            except Exception:
                pass
        if d.txsty in ST:
            ds.dxf.dimtxsty = ST[d.txsty]
        arrows = {}
        for key in ("dimblk", "dimblk1", "dimblk2", "ldrblk"):
            bh = d.get(key)
            nm = raw_names.get(bh)
            if nm:
                arrows[key] = nm
        try:
            def arrow(nm):
                if nm.startswith("_") and nm[1:].upper() in ACAD_ARROWS:
                    return nm[1:].upper()
                return nm
            ds.set_arrows(blk=arrow(arrows["dimblk"]) if "dimblk" in arrows else "",
                          blk1=arrow(arrows.get("dimblk1", "")), blk2=arrow(arrows.get("dimblk2", "")),
                          ldrblk=arrow(arrows.get("ldrblk", "")))
        except Exception:
            pass
        DS[h] = name
    if DS:
        doc.header["$DIMSTYLE"] = next(iter(DS.values()))

    # --- entities grouped by owner ---
    ents = {h: d for h, d in A.items() if d.get("entity")}
    by_owner = defaultdict(list)
    for h, d in ents.items():
        if d.mode == 0 and d.owner is not None:
            by_owner[d.owner].append(h)

    texts = sorted(d.ht for d in ents.values() if d.t in (1, 44) and d.get("ht", 0) > 0)
    unit = texts[len(texts) // 2] if texts else None
    if unit is None:
        xs = [p[0] for d in ents.values() if d.t == 19 for p in (d.a, d.b)]
        unit = (max(xs) - min(xs)) / 400 if xs else 1.0
    doc.layers.add(MISSING_LAYER, color=1) if MISSING_LAYER not in doc.layers else None

    def layer_of(h):
        name = LN.get(h)
        if name is None:  # the layer itself was lost: keep its objects together on a stand-in layer
            name = LN[h] = f"LOST-LAYER-{h:X}"
            doc.layers.add(name)
            stats_lost_layers.add(name)
        return name

    stats_lost_layers: set[str] = set()

    def attrs(d):
        a = {"layer": layer_of(d.layer)}
        c = d.color
        if c != 256:
            a["color"] = c if 0 <= c <= 256 else 7
        lt = d.lt
        if lt in LT and LT[lt] in doc.linetypes:
            a["linetype"] = LT[lt]
        elif lt == 1:
            a["linetype"] = "BYBLOCK"
        if d.lts != 1.0:
            a["ltscale"] = d.lts
        if d.inv & 1:
            a["invisible"] = 1
        lw = _lw(d.lw)
        if lw != -1:
            a["lineweight"] = lw
        return a

    def ext(a, d, key="ext"):
        e = d.get(key)
        if e and tuple(round(v, 12) for v in e) != (0.0, 0.0, 1.0):
            a["extrusion"] = e

    deg = math.degrees
    missing_blocks = Counter()

    def text_attrs(d):
        a = attrs(d)
        a.update(insert=(*d.ins, d.z), height=d.ht, rotation=deg(d.rot), width=d.wf, oblique=deg(d.ob),
                 style=ST.get(d.style, "Standard"), text_generation_flag=d.gen, halign=d.ha, valign=d.va)
        if d.ha or d.va:
            a["align_point"] = (*d.al, d.z)
        if d.th:
            a["thickness"] = d.th
        ext(a, d)
        return a

    def add(L, d):
        t = d.t
        a = attrs(d)
        if t == 19:
            if d.th:
                a["thickness"] = d.th
            ext(a, d)
            L.add_line(d.a, d.b, a)
        elif t == 18:
            ext(a, d)
            L.add_circle(d.c, d.r, a)
        elif t == 17:
            ext(a, d)
            L.add_arc(d.c, d.r, deg(d.sa), deg(d.ea), dxfattribs=a)
        elif t == 27:
            L.add_point(d.p, a)
        elif t == 1:
            L.add_text(s(d.text), dxfattribs=text_attrs(d))
        elif t == 3:
            ta = text_attrs(d)
            ta["prompt"] = s(d.prompt)
            ta["flags"] = d.aflags
            L.add_attdef(s(d.tag), insert=ta.pop("insert"), text=s(d.text), dxfattribs=ta)
        elif t == 44:
            a.update(insert=d.ins, text_direction=d.xd, width=d.w, char_height=d.ht, attachment_point=d.att or 1,
                     style=ST.get(d.style, "Standard"), line_spacing_style=d.ls or 1, line_spacing_factor=d.lf or 1.0)
            ext(a, d)
            L.add_mtext(s(d.text), dxfattribs=a)
        elif t == 77:
            a["elevation"] = d.el
            if d.th:
                a["thickness"] = d.th
            ext(a, d)
            e = L.add_lwpolyline([(*p, *q, b) for p, q, b in zip(d.pts, d.wid, d.bul)], format="xyseb", close=d.closed, dxfattribs=a)
            if d.cw:
                e.dxf.const_width = d.cw
        elif t == 15:
            vs = _vertices(d, 10)
            if not vs:
                raise ValueError("no vertices")
            ext(a, d)
            e = L.add_polyline2d([(*v.p[:2], v.sw, v.ew, v.bulge) for v in vs if not v.vf & 16], format="xyseb",
                                 close=bool(d.pf & 1), dxfattribs=a)
            e.dxf.elevation = (0, 0, d.el)
            if d.sw or d.ew:
                e.dxf.default_start_width, e.dxf.default_end_width = d.sw, d.ew
        elif t == 16:
            vs = _vertices(d, 11)
            if not vs:
                raise ValueError("no vertices")
            L.add_polyline3d([v.p for v in vs if not v.vf & 16], close=bool(d.pf & 1), dxfattribs=a)
        elif t in (31, 32):
            if d.th:
                a["thickness"] = d.th
            ext(a, d)
            (L.add_solid if t == 31 else L.add_trace)(d.pts, dxfattribs=a)
        elif t == 28:
            e = L.add_3dface(d.pts, dxfattribs=a)
            if d.invis:
                e.dxf.invisible_edges = d.invis
        elif t == 35:
            ext(a, d)
            L.add_ellipse(d.c, d.major, d.ratio, d.sp, d.ep, dxfattribs=a)
        elif t == 36:
            if d.scenario == 2:
                e = L.add_spline(d.fit, degree=d.deg, dxfattribs=a)
            else:
                e = L.add_spline(dxfattribs=a)
                e.dxf.degree = d.deg
                e.control_points = d.ctrl
                e.knots = d.knots
                if d.weights:
                    e.weights = d.weights
                e.dxf.flags = (1 if d.closed else 0) | (2 if d.periodic else 0) | (4 if d.rational else 0) | 8
        elif t == 40:
            L.add_ray(d.p, d.v, dxfattribs=a)
        elif t == 41:
            L.add_xline(d.p, d.v, dxfattribs=a)
        elif t in (7, 8):
            name = BN.get(d.blk)
            if name is None:
                nm = raw_names.get(d.blk)
                if nm is None or nm.startswith("*"):
                    raise ValueError("block lost")
                name = nm
            a.update(xscale=d.s[0], yscale=d.s[1], zscale=d.s[2], rotation=deg(d.rot))
            ext(a, d)
            if t == 8:
                a.update(column_count=d.cols, row_count=d.rows, column_spacing=d.colsp, row_spacing=d.rowsp)
            ins = L.add_blockref(name, d.ins, a)
            if d.has_attribs:
                for ah in _chain(d.h, 2):
                    ad = ents[ah]
                    ta = text_attrs(ad)
                    ta["flags"] = ad.aflags
                    ins.add_attrib(s(ad.tag), s(ad.text), insert=ta.pop("insert"), dxfattribs=ta)
            if name in missing_names and L is msp:
                m = {"layer": MISSING_LAYER}
                x, y = d.ins[:2]
                msp.add_circle((x, y), unit, m)
                msp.add_text("? " + name, height=unit * 0.8, dxfattribs={**m, "insert": (x + unit * 1.2, y)})
                missing_blocks[name] += 1
        elif t in (21, 22, 25, 26):
            style = DS.get(d.ds, "Standard")
            override = {}
            text = s(d.text) or "<>"
            if t in (21, 22):
                p1, p2, base = Vec2(d.p13[:2]), Vec2(d.p14[:2]), Vec2(d.p10[:2])
                angle = deg(d.rot) if t == 21 else (p2 - p1).angle_deg
                u = Vec2.from_deg_angle(angle)
                geom = abs((p2 - p1).dot(u))
                if geom > 1e-12 and d.meas > 0 and abs(d.meas / geom - 1) > 1e-6:
                    override["dimlfac"] = d.meas / geom
                ext(a, d)
                dim = L.add_linear_dim(base=base, p1=p1, p2=p2, angle=angle, text=text, dimstyle=style,
                                       override=override, dxfattribs=a)
            else:
                p10, p15 = Vec3(d.p10), Vec3(d.p15)
                if t == 25:
                    dim = L.add_radius_dim(center=p10, mpoint=p15, text=text, dimstyle=style, override=override, dxfattribs=a)
                else:
                    dim = L.add_diameter_dim(center=(p10 + p15) / 2, mpoint=p15, text=text, dimstyle=style,
                                             override=override, dxfattribs=a)
            dim.render()
        elif t == 78:
            a.setdefault("color", 256)
            ext(a, d)
            hatch = L.add_hatch(dxfattribs=a)
            hatch.dxf.hatch_style = d.hs
            hatch.dxf.elevation = (0, 0, d.el)
            for f, kind, closed, P in d.paths:
                if kind == "p":
                    hatch.paths.add_polyline_path(P, is_closed=closed, flags=f)
                    continue
                e = hatch.paths.add_edge_path(flags=f)
                for sg in P:
                    if sg[0] == 1:
                        e.add_line(sg[1], sg[2])
                    elif sg[0] == 2:
                        if sg[5]:
                            e.add_arc(sg[1], sg[2], deg(sg[3]), deg(sg[4]), True)
                        else:
                            e.add_arc(sg[1], sg[2], 360 - deg(sg[4]), 360 - deg(sg[3]), False)
                    elif sg[0] == 3:
                        if sg[6]:
                            e.add_ellipse(sg[1], sg[2], sg[3], deg(sg[4]), deg(sg[5]), True)
                        else:
                            e.add_ellipse(sg[1], sg[2], sg[3], 360 - deg(sg[5]), 360 - deg(sg[4]), False)
                    else:
                        e.add_spline(control_points=[c[0] for c in sg[3]], knot_values=sg[2], degree=sg[1],
                                     weights=[c[1] for c in sg[3]] if sg[4] else None)
            if not d.solid:
                hatch.set_pattern_fill(s(d.name), color=a["color"], angle=deg(d.ang), scale=d.sc or 1.0,
                                       double=d.dbl, definition=[[deg(q[0]), q[1], q[2], q[3]] for q in d.defs])
            else:
                hatch.set_solid_fill(color=a["color"])
        elif t >= 500 and d.gfx:
            from ezdxf.proxygraphic import ProxyGraphic

            n = 0
            for e in ProxyGraphic(d.gfx, doc).virtual_entities():
                e.dxf.layer = a["layer"]
                if e.dxf.is_supported("style") and e.dxf.get("style", "Standard") not in doc.styles:
                    e.dxf.style = "Standard"
                L.add_entity(e)
                n += 1
            if not n:
                raise ValueError("empty graphics")
        else:
            raise NotImplementedError
        return True

    def _chain(owner, kind_t):
        hs = [h for h in by_owner.get(owner, []) if ents[h].t == kind_t]
        return sorted(hs)

    def _vertices(d, vt):
        found = {h: ents[h] for h in by_owner.get(d.h, []) if ents[h].t == vt}
        if not found:
            return []
        order, h, seen = [], d.get("first"), set()
        while h in found and h not in seen:
            seen.add(h)
            order.append(found[h])
            if h == d.get("last"):
                break
            h = found[h].get("next")
        if len(order) != len(found):
            order = [found[k] for k in sorted(found)]
        return order

    filled = {d.owner for d in ents.values() if d.mode == 0 and d.t not in (4, 5)}
    missing_names = set()
    for h, name in BN.items():
        if h not in filled:
            missing_names.add(name)
            doc.blocks.get(name).add_point((0, 0), {"layer": MISSING_LAYER})

    owned_types = {2, 6, 10, 11, 12, 13, 14}  # attributes, vertices, seqend: written with their owner
    for h in sorted(ents):
        d = ents[h]
        if d.t in (4, 5) or d.t in owned_types:
            continue
        if d.mode == 2:
            L = msp
        elif d.mode == 1:
            L = psp
        else:
            kind = special.get(d.owner)
            if kind == "msp":
                L = msp
            elif kind == "psp":
                L = psp
            elif d.owner in BN:
                L = doc.blocks.get(BN[d.owner])
            elif kind == "anon":
                stats["rebuilt elsewhere"] += 1
                continue
            else:
                if d.owner in ents:
                    continue  # owned by another entity
                skipped["in a lost block or layout"] += 1
                continue
        try:
            add(L, d)
            stats[TYPE_NAMES.get(d.t, "custom object")] += 1
        except NotImplementedError:
            skipped[TYPE_NAMES.get(d.t, "custom object without graphics")] += 1
        except Exception:
            skipped[TYPE_NAMES.get(d.t, "custom object") + " (damaged)"] += 1

    if not len(msp) and not len(psp):
        return None, "nothing could be drawn from the surviving objects"
    try:
        from ezdxf import bbox

        box = bbox.extents(msp, fast=True)
        if box.has_data:
            doc.set_modelspace_vport(height=max(box.size.y, box.size.x / 1.6) * 1.05, center=box.center.xy)
    except Exception:
        pass
    doc.audit()
    info = {"lost_layers": len(stats_lost_layers), "stats": stats, "skipped": skipped, "missing_blocks": missing_blocks, "failed": failed,
            "codepage": cp, "objects_total": len(objs), "objects_lost": sum(1 for o in objs.values() if o < LOST_END)}
    return doc, info


def recover(enc: Encrypted, out_path: str) -> Result:
    w = enc.data
    if not enc.head.startswith(b"AC10"):
        return Result("failed", "this does not look like a DWG drawing")
    import importlib.util
    import logging

    if importlib.util.find_spec("ezdxf") is not None:
        logging.getLogger("ezdxf").setLevel(logging.CRITICAL)
    else:
        return Result("failed", "the ezdxf Python package is needed for drawings (pip install ezdxf)")
    doc, info = build_dxf(enc, w)
    if doc is None:
        return Result("failed", info)
    base = os.path.splitext(out_path)[0]
    dxf_path = base + ".dxf"
    doc.saveas(dxf_path)
    outputs = [dxf_path]
    dwg_note = ""
    conv = _find_dxf2dwg()
    if conv:
        dwg_path = base + ".dwg"
        ok = _to_dwg(conv, dxf_path, dwg_path, sum(info["stats"].values()))
        if ok:
            outputs.insert(0, dwg_path)
        else:
            dwg_note = " (the DWG copy could not be made; open the DXF in AutoCAD and save it as DWG)"
    else:
        dwg_note = " (saved as DXF: open it in AutoCAD and use Save As > DWG)"

    st = info["stats"]
    drawn = sum(st.values())
    msg = f"{drawn} drawing objects rebuilt{dwg_note}"
    if info["missing_blocks"]:
        names = ", ".join(f"{n} x{c}" for n, c in info["missing_blocks"].most_common(6))
        msg += f"; symbols whose definition was lost are marked in red on layer {MISSING_LAYER}: {names}"
    if info["lost_layers"]:
        msg += f"; {info['lost_layers']} layer(s) whose name was lost are called LOST-LAYER-..."
    if info["skipped"]:
        msg += "; left out: " + ", ".join(f"{n} x{c}" for n, c in info["skipped"].most_common(6))
    if info["codepage"] != "cp1252":
        msg += f"; text read with code page {info['codepage']}"
    return Result("partial", msg, outputs)


def _to_dwg(conv: str, dxf_path: str, dwg_path: str, expected: int) -> bool:
    flags = {"creationflags": 0x08000000} if os.name == "nt" else {}  # no console window
    try:
        subprocess.run([conv, "--as", "r2000", "-y", "-o", dwg_path, dxf_path], capture_output=True, timeout=300, **flags)
        with open(dwg_path, "rb") as f:
            if f.read(6) != b"AC1015":
                raise OSError("not a DWG")
        back = os.path.join(os.path.dirname(conv), "dwg2dxf.exe" if os.name == "nt" else "dwg2dxf")
        if not os.path.isfile(back):
            back = shutil.which("dwg2dxf")
        if back:  # read the DWG back and check that nothing went missing in the conversion
            import ezdxf
            from ezdxf import recover as ezrecover

            with tempfile.TemporaryDirectory() as tmp:
                t = os.path.join(tmp, "check.dxf")
                subprocess.run([back, "-y", "-o", t, dwg_path], capture_output=True, timeout=300, **flags)
                d2, _ = ezrecover.readfile(t)
                got = len(d2.modelspace()) + len(d2.paperspace())
                ref = ezdxf.readfile(dxf_path)
                want = len(ref.modelspace()) + len(ref.paperspace())
                if got < want * 0.98:
                    raise OSError(f"DWG check: {got} of {want} objects")
        return True
    except Exception:
        try:
            os.remove(dwg_path)
        except OSError:
            pass
        return False
