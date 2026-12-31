"""Rebuild a PDF from the objects that survived after the encrypted 150 KB.

Each surviving object is copied byte for byte. A new page tree, catalogue
and cross-reference table are written, page attributes inherited from lost
parent nodes are filled in, and every page that was lost is replaced by a
page that says so, so the page numbers of the rest stay right.
"""
from __future__ import annotations

import re
import zlib
from collections import Counter

from .core import LOST_END, Encrypted, Result

OBJ_RE = re.compile(rb"(?<![0-9])(\d{1,7})[ \t\r\n\f\0]+(\d{1,5})[ \t\r\n\f\0]+obj(?![A-Za-z])")
REF_RE = re.compile(rb"(\d+)\s+(\d+)\s+R(?![A-Za-z])")
WS = b" \t\r\n\f\0"
INHERITED = (b"MediaBox", b"CropBox", b"Resources", b"Rotate")


class Obj:
    __slots__ = ("num", "gen", "body", "pos")

    def __init__(self, num: int, gen: int, body: bytes, pos: int):
        self.num, self.gen, self.body, self.pos = num, gen, body, pos


def _skip_ws(b: bytes, i: int) -> int:
    while i < len(b) and b[i] in WS:
        i += 1
    return i


def _string_end(b: bytes, i: int) -> int:
    """Index after the literal string that starts with '(' at i."""
    lvl = 0
    n = len(b)
    while i < n:
        ch = b[i]
        if ch == 0x5C:
            i += 2
            continue
        if ch == 0x28:
            lvl += 1
        elif ch == 0x29:
            lvl -= 1
            if lvl == 0:
                return i + 1
        i += 1
    return n


def _balanced(b: bytes, i: int, open_: bytes, close: bytes) -> int:
    """Index after the matching close of a << >> or [ ] that starts at i."""
    depth = 0
    n = len(b)
    while i < n:
        ch = b[i : i + 1]
        if ch == b"(":
            i = _string_end(b, i)
            continue
        if ch == b"<" and b[i + 1 : i + 2] != b"<" and open_ != b"<":
            j = b.find(b">", i)
            i = n if j < 0 else j + 1
            continue
        if b[i : i + len(open_)] == open_:
            depth += 1
            i += len(open_)
            continue
        if b[i : i + len(close)] == close:
            depth -= 1
            i += len(close)
            if depth == 0:
                return i
            continue
        i += 1
    return -1


def top_dict(body: bytes) -> tuple[int, int]:
    i = _skip_ws(body, 0)
    if body[i : i + 2] != b"<<":
        return -1, -1
    return i, _balanced(body, i, b"<<", b">>")


def dict_get(d: bytes, key: bytes) -> bytes | None:
    """Value of /key at the top level of a dictionary text (<< ... >>)."""
    i = 2
    n = len(d) - 2
    while i < n:
        c = d[i : i + 1]
        if c == b"/":
            j = i + 1
            while j < n and d[j] not in WS and d[j : j + 1] not in b"/[]<>()":
                j += 1
            name = d[i + 1 : j]
            k = _skip_ws(d, j)
            end = _value_end(d, k)
            if name == key:
                return d[k:end].strip()
            i = end
            continue
        if c in (b"<", b"[", b"("):
            i = _value_end(d, i)
            continue
        i += 1
    return None


def _value_end(d: bytes, k: int) -> int:
    if d[k : k + 2] == b"<<":
        e = _balanced(d, k, b"<<", b">>")
    elif d[k : k + 1] == b"[":
        e = _balanced(d, k, b"[", b"]")
    elif d[k : k + 1] == b"(":
        e = _string_end(d, k)
    elif d[k : k + 1] == b"<":
        e = d.find(b">", k) + 1
    else:
        m = re.compile(rb"\d+\s+\d+\s+R(?![A-Za-z])").match(d, k)
        if m:
            return m.end()
        e = k + 1 if d[k : k + 1] == b"/" else k
        while e < len(d) and d[e] not in WS and d[e : e + 1] not in b"/[]<>()":
            e += 1
    return e if e > k else k + 1


def dict_set(d: bytes, key: bytes, value: bytes) -> bytes:
    old = dict_get(d, key)
    if old is not None:
        m = re.compile(rb"/" + re.escape(key) + rb"(?![A-Za-z0-9])\s*").search(d)
        if m:
            s = m.end()
            e = _value_end(d, s)
            return d[: m.start()] + b"/" + key + b" " + value + d[e:]
    return d[:2] + b"/" + key + b" " + value + b" " + d[2:]


def _type(body: bytes) -> bytes | None:
    s, e = top_dict(body)
    if s < 0 or e < 0:
        return None
    t = dict_get(body[s:e], b"Type")
    return t[1:] if t and t.startswith(b"/") else None


def scan(buf: bytes, start: int) -> dict[int, Obj]:
    objs: dict[int, Obj] = {}
    pos = start
    n = len(buf)
    while True:
        m = OBJ_RE.search(buf, pos)
        if not m:
            break
        num, gen = int(m[1]), int(m[2])
        s = m.end()
        nxt_stream = buf.find(b"stream", s)
        nxt_endobj = buf.find(b"endobj", s)
        if nxt_endobj < 0:
            break
        if 0 <= nxt_stream < nxt_endobj and buf[nxt_stream - 3 : nxt_stream] != b"end":
            ds = nxt_stream + 6
            if buf[ds : ds + 2] == b"\r\n":
                ds += 2
            elif buf[ds : ds + 1] in (b"\n", b"\r"):
                ds += 1
            dict_text = buf[s:nxt_stream]
            de = -1
            lm = re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R)", dict_text)
            if lm:
                cand = ds + int(lm[1])
                k = _skip_ws(buf, cand)
                if buf[k : k + 9] == b"endstream":
                    de = cand
            if de < 0:
                es = buf.find(b"endstream", ds)
                if es < 0:
                    break
                de = es
                while de > ds and buf[de - 1] in b"\r\n":
                    de -= 1
            es = buf.find(b"endstream", de)
            eo = buf.find(b"endobj", es)
            if es < 0 or eo < 0:
                break
            dict_part = buf[s:nxt_stream].rstrip()
            ds_, de_ = top_dict(dict_part)
            if ds_ >= 0 and de_ > 0:
                d = dict_set(dict_part[ds_:de_], b"Length", str(de - ds).encode())
                body = b"\n" + d + b"\nstream\n" + buf[ds:de] + b"\nendstream\n"
            else:
                body = buf[s:eo]
            end = eo + 6
        else:
            body = buf[s:nxt_endobj]
            end = nxt_endobj + 6
        objs[num] = Obj(num, gen, body, m.start())
        pos = end
        if pos >= n:
            break
    return objs


def _stream_data(body: bytes) -> bytes | None:
    i = body.find(b"stream")
    if i < 0:
        return None
    j = i + 6
    if body[j : j + 2] == b"\r\n":
        j += 2
    elif body[j : j + 1] in b"\r\n":
        j += 1
    e = body.rfind(b"endstream")
    return body[j:e].rstrip(b"\r\n")


def expand_object_streams(objs: dict[int, Obj]) -> int:
    added = 0
    for o in list(objs.values()):
        if _type(o.body) != b"ObjStm":
            continue
        s, e = top_dict(o.body)
        d = o.body[s:e]
        if b"/FlateDecode" not in d or dict_get(d, b"DecodeParms"):
            continue
        try:
            raw = zlib.decompress(_stream_data(o.body) or b"")
            count = int(dict_get(d, b"N") or 0)
            first = int(dict_get(d, b"First") or 0)
        except (zlib.error, ValueError):
            continue
        head = raw[:first].split()
        pairs = [(int(head[i]), int(head[i + 1])) for i in range(0, min(len(head), 2 * count) - 1, 2)]
        for k, (num, off) in enumerate(pairs):
            end = first + pairs[k + 1][1] if k + 1 < len(pairs) else len(raw)
            if num not in objs:
                objs[num] = Obj(num, 0, b"\n" + raw[first + off : end].strip() + b"\n", o.pos)
                added += 1
    return added


def _ref(v: bytes | None) -> int | None:
    if not v:
        return None
    m = REF_RE.match(v)
    return int(m[1]) if m else None


def _trailer_info(buf: bytes, objs: dict[int, Obj]) -> dict[bytes, bytes]:
    info: dict[bytes, bytes] = {}
    t = buf.rfind(b"trailer")
    if t >= LOST_END:
        k = _skip_ws(buf, t + 7)
        e = _balanced(buf, k, b"<<", b">>")
        if e > 0:
            d = buf[k:e]
            for key in (b"Root", b"Info", b"Encrypt", b"ID"):
                v = dict_get(d, key)
                if v:
                    info[key] = v
    for o in sorted(objs.values(), key=lambda o: o.pos):
        if _type(o.body) == b"XRef":
            s, e = top_dict(o.body)
            for key in (b"Root", b"Info", b"Encrypt", b"ID"):
                v = dict_get(o.body[s:e], key)
                if v:
                    info[key] = v
    return info


def _with_entries(body: bytes, entries: dict[bytes, bytes]) -> bytes:
    s, e = top_dict(body)
    if s < 0:
        return body
    d = body[s:e]
    for k, v in entries.items():
        d = dict_set(d, k, v)
    return body[:s] + d + body[e:]


LOST_PAGE_TEXT = b"BT /F1 24 Tf 72 %d Td (This page was lost: the ransomware encrypted it.) Tj ET"


def recover(enc: Encrypted, out_path: str) -> Result:
    buf = enc.data
    objs = scan(buf, LOST_END)
    if not objs:
        return Result("failed", "no PDF objects survived (the whole PDF was in the encrypted part)")
    expanded = expand_object_streams(objs)
    info = _trailer_info(buf, objs)
    encrypted_pdf = b"Encrypt" in info
    if encrypted_pdf and _ref(info[b"Encrypt"]) not in objs:
        return Result("failed", "password-protected PDF whose security dictionary was lost")
    for num in [n for n, o in objs.items() if _type(o.body) in (b"XRef", b"ObjStm")]:
        del objs[num]

    types = {n: _type(o.body) for n, o in objs.items()}
    pages_all = [n for n, t in types.items() if t == b"Page"]
    if not pages_all:
        return Result("failed", "no pages survived")

    # Walk the original page tree, as far as it survived, for page order and inherited values.
    root = _ref(info.get(b"Root"))
    if root not in objs:
        root = next((n for n, t in types.items() if t == b"Catalog"), None)
    order: list[int | None] = []
    inherited: dict[int, dict[bytes, bytes]] = {}
    total_known = None
    seen: set[int] = set()

    def walk(num: int, inh: dict[bytes, bytes], depth: int = 0) -> None:
        if depth > 64 or num in seen:
            return
        seen.add(num)
        o = objs.get(num)
        if o is None:
            order.append(None)  # a lost subtree; one or more pages lost
            return
        s, e = top_dict(o.body)
        d = o.body[s:e]
        if types.get(num) == b"Page":
            order.append(num)
            inherited[num] = inh
            return
        inh = dict(inh)
        for key in INHERITED:
            v = dict_get(d, key)
            if v is not None:
                inh[key] = v
        kids = dict_get(d, b"Kids") or b""
        for m in REF_RE.finditer(kids):
            walk(int(m[1]), inh, depth + 1)

    tree_root = None
    if root in objs:
        s, e = top_dict(objs[root].body)
        tree_root = _ref(dict_get(objs[root].body[s:e], b"Pages"))
    if tree_root is None:
        tops = [n for n, t in types.items() if t == b"Pages"]
        parents = set()
        for n in tops:
            s, e = top_dict(objs[n].body)
            p = _ref(dict_get(objs[n].body[s:e], b"Parent"))
            if p is not None:
                parents.add(n)
        roots = [n for n in tops if n not in parents]
        tree_root = roots[0] if roots else None
    if tree_root in objs:
        s, e = top_dict(objs[tree_root].body)
        try:
            total_known = int(dict_get(objs[tree_root].body[s:e], b"Count") or 0) or None
        except ValueError:
            total_known = None
        walk(tree_root, {})
    reached = {n for n in order if n is not None}
    orphans = sorted((n for n in pages_all if n not in reached), key=lambda n: objs[n].pos)
    if not reached:
        order = list(orphans)
    else:
        order += orphans

    # Fill lost-page gaps: a lost subtree stands for (total - found) pages in all.
    found = sum(1 for n in order if n is not None)
    gaps = [i for i, n in enumerate(order) if n is None]
    missing = max(0, (total_known or found) - found)
    if gaps and missing:
        per = [missing // len(gaps) + (1 if k < missing % len(gaps) else 0) for k in range(len(gaps))]
        new_order: list[int | None] = []
        g = 0
        for n in order:
            if n is None:
                new_order += [None] * per[g]
                g += 1
            else:
                new_order.append(n)
        order = new_order
    else:
        order = [n for n in order if n is not None]

    boxes = Counter()
    for n in pages_all:
        s, e = top_dict(objs[n].body)
        mb = dict_get(objs[n].body[s:e], b"MediaBox") or inherited.get(n, {}).get(b"MediaBox")
        if mb and mb.startswith(b"["):
            boxes[mb] += 1
    default_box = boxes.most_common(1)[0][0] if boxes else b"[0 0 612 792]"

    top = max(objs) + 1
    pages_num, catalog_num, font_num = top, top + 1, top + 2
    nxt = top + 3
    # the old page tree is replaced by a new one
    out_objs: dict[int, tuple[int, bytes]] = {n: (o.gen, o.body) for n, o in objs.items() if types.get(n) != b"Pages"}
    kids: list[int] = []
    lost_pages = 0
    for n in order:
        if n is None:
            lost_pages += 1
            y = 400
            try:
                y = int(float(default_box.strip(b"[]").split()[3]) / 2)
            except (IndexError, ValueError):
                pass
            content = LOST_PAGE_TEXT % y
            out_objs[nxt] = (0, b"\n<< /Length %d >>\nstream\n%s\nendstream\n" % (len(content), content))
            out_objs[nxt + 1] = (0, b"\n<< /Type /Page /Parent %d 0 R /MediaBox %s /Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>\n" % (pages_num, default_box, font_num, nxt))
            kids.append(nxt + 1)
            nxt += 2
            continue
        gen, body = out_objs[n]
        s, e = top_dict(body)
        d = body[s:e]
        entries = {b"Parent": b"%d 0 R" % pages_num}
        for key, v in inherited.get(n, {}).items():
            if dict_get(d, key) is None:
                entries[key] = v
        if dict_get(d, b"MediaBox") is None and b"MediaBox" not in entries:
            entries[b"MediaBox"] = default_box
        out_objs[n] = (gen, _with_entries(body, entries))
        kids.append(n)

    out_objs[pages_num] = (0, b"\n<< /Type /Pages /Count %d /Kids [%s] >>\n" % (len(kids), b" ".join(b"%d 0 R" % k for k in kids)))
    out_objs[font_num] = (0, b"\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\n")
    if root in objs:
        out_objs[catalog_num] = (0, _with_entries(objs[root].body, {b"Pages": b"%d 0 R" % pages_num}))
    else:
        out_objs[catalog_num] = (0, b"\n<< /Type /Catalog /Pages %d 0 R >>\n" % pages_num)

    size = max(out_objs) + 1
    parts = [b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"]
    offsets: dict[int, int] = {}
    pos = len(parts[0])
    for n in sorted(out_objs):
        gen, body = out_objs[n]
        chunk = b"%d %d obj" % (n, gen) + body + (b"" if body.endswith(b"\n") else b"\n") + b"endobj\n"
        offsets[n] = pos
        parts.append(chunk)
        pos += len(chunk)
    xref = [b"xref\n0 %d\n" % size, b"0000000000 65535 f \n"]
    for n in range(1, size):
        if n in offsets:
            xref.append(b"%010d %05d n \n" % (offsets[n], out_objs[n][0]))
        else:
            xref.append(b"0000000000 00000 f \n")
    trailer = b"trailer\n<< /Size %d /Root %d 0 R" % (size, catalog_num)
    for key in (b"Info", b"Encrypt", b"ID"):
        v = info.get(key)
        if v and (key == b"ID" or _ref(v) in out_objs):
            trailer += b" /" + key + b" " + v
    trailer += b" >>\nstartxref\n%d\n%%%%EOF\n" % pos
    with open(out_path, "wb") as f:
        f.write(b"".join(parts) + b"".join(xref) + trailer)

    damaged = 0
    for n in order:
        if n is not None and _missing_refs(n, objs):
            damaged += 1
    kept = len(kids) - lost_pages
    note = f"{kept} of {len(kids)} pages recovered"
    if damaged:
        note += f"; {damaged} of them lost part of their content (pictures, text or fonts stored in the encrypted part)"
    if lost_pages:
        note += f"; {lost_pages} lost page(s) are marked in the file"
    if expanded:
        note += f"; {expanded} objects unpacked from object streams"
    return Result("recovered" if not (lost_pages or damaged) else "partial", note, [out_path])


def _missing_refs(page: int, objs: dict[int, Obj], limit: int = 2000) -> bool:
    """True when the page's content, or something it uses, was lost."""
    todo, seen = [page], set()
    while todo and len(seen) < limit:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        o = objs.get(n)
        if o is None:
            return True
        body = o.body
        i = body.find(b"stream")
        head = body if i < 0 else body[:i]
        for m in REF_RE.finditer(head):
            k = int(m[1])
            if n == page and re.search(rb"/Parent\s+%d\s+\d+\s+R" % k, head):
                continue
            if k not in seen:
                todo.append(k)
    return False
