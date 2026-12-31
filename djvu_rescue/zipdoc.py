"""ZIP-based files: Word/Excel/PowerPoint (docx, xlsx, pptx), OpenDocument,
zip archives, EPUB and so on.

The ZIP index sits at the end of the file, so it survives. Every entry that
starts after the encrypted 150 KB can be read again. Parts a document needs
and that are usually at the start ([Content_Types].xml, _rels/.rels,
mimetype) are written anew.
"""
from __future__ import annotations

import io
import os
import re
import zipfile

from .core import Encrypted, Result

OOXML = {".docx", ".docm", ".dotx", ".xlsx", ".xlsm", ".xltx", ".pptx", ".pptm", ".potx", ".ppsx", ".vsdx"}
ODF = {
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    ".odg": "application/vnd.oasis.opendocument.graphics",
}
ZIP_EXT = {".zip", ".jar", ".apk", ".epub", ".xps", ".oxps", ".kmz", ".3mf", ".cbz", ".aar", ".ipa", ".nupkg", ".whl"}

_O = "application/vnd.openxmlformats-officedocument."
MAIN = {
    "word/document.xml": _O + "wordprocessingml.document.main+xml",
    "xl/workbook.xml": _O + "spreadsheetml.sheet.main+xml",
    "ppt/presentation.xml": _O + "presentationml.presentation.main+xml",
}
MACRO_MAIN = {
    "word/document.xml": "application/vnd.ms-word.document.macroEnabled.main+xml",
    "xl/workbook.xml": "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    "ppt/presentation.xml": "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
}
PARTS = [
    (r"word/styles\.xml", _O + "wordprocessingml.styles+xml"),
    (r"word/settings\.xml", _O + "wordprocessingml.settings+xml"),
    (r"word/fontTable\.xml", _O + "wordprocessingml.fontTable+xml"),
    (r"word/webSettings\.xml", _O + "wordprocessingml.webSettings+xml"),
    (r"word/numbering\.xml", _O + "wordprocessingml.numbering+xml"),
    (r"word/footnotes\.xml", _O + "wordprocessingml.footnotes+xml"),
    (r"word/endnotes\.xml", _O + "wordprocessingml.endnotes+xml"),
    (r"word/comments\.xml", _O + "wordprocessingml.comments+xml"),
    (r"word/header\d*\.xml", _O + "wordprocessingml.header+xml"),
    (r"word/footer\d*\.xml", _O + "wordprocessingml.footer+xml"),
    (r"(word|xl|ppt)/theme/theme\d*\.xml", _O + "theme+xml"),
    (r"(word|xl|ppt)/charts/chart\d*\.xml", _O + "drawingml.chart+xml"),
    (r"xl/worksheets/sheet\d*\.xml", _O + "spreadsheetml.worksheet+xml"),
    (r"xl/chartsheets/sheet\d*\.xml", _O + "spreadsheetml.chartsheet+xml"),
    (r"xl/styles\.xml", _O + "spreadsheetml.styles+xml"),
    (r"xl/sharedStrings\.xml", _O + "spreadsheetml.sharedStrings+xml"),
    (r"xl/calcChain\.xml", _O + "spreadsheetml.calcChain+xml"),
    (r"xl/tables/table\d*\.xml", _O + "spreadsheetml.table+xml"),
    (r"xl/comments\d*\.xml", _O + "spreadsheetml.comments+xml"),
    (r"xl/drawings/drawing\d*\.xml", _O + "drawing+xml"),
    (r"xl/pivotTables/pivotTable\d*\.xml", _O + "spreadsheetml.pivotTable+xml"),
    (r"xl/pivotCache/pivotCacheDefinition\d*\.xml", _O + "spreadsheetml.pivotCacheDefinition+xml"),
    (r"xl/pivotCache/pivotCacheRecords\d*\.xml", _O + "spreadsheetml.pivotCacheRecords+xml"),
    (r"ppt/slides/slide\d*\.xml", _O + "presentationml.slide+xml"),
    (r"ppt/slideLayouts/slideLayout\d*\.xml", _O + "presentationml.slideLayout+xml"),
    (r"ppt/slideMasters/slideMaster\d*\.xml", _O + "presentationml.slideMaster+xml"),
    (r"ppt/notesSlides/notesSlide\d*\.xml", _O + "presentationml.notesSlide+xml"),
    (r"ppt/notesMasters/notesMaster\d*\.xml", _O + "presentationml.notesMaster+xml"),
    (r"ppt/handoutMasters/handoutMaster\d*\.xml", _O + "presentationml.handoutMaster+xml"),
    (r"ppt/presProps\.xml", _O + "presentationml.presProps+xml"),
    (r"ppt/viewProps\.xml", _O + "presentationml.viewProps+xml"),
    (r"ppt/tableStyles\.xml", _O + "presentationml.tableStyles+xml"),
    (r"docProps/core\.xml", "application/vnd.openxmlformats-package.core-properties+xml"),
    (r"docProps/app\.xml", _O + "extended-properties+xml"),
    (r"docProps/custom\.xml", _O + "custom-properties+xml"),
]
DEFAULTS = {
    "rels": "application/vnd.openxmlformats-package.relationships+xml",
    "xml": "application/xml",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "emf": "image/x-emf",
    "wmf": "image/x-wmf",
    "svg": "image/svg+xml",
    "bin": "application/vnd.openxmlformats-officedocument.oleObject",
    "vml": "application/vnd.openxmlformats-officedocument.vmlDrawing",
    "wav": "audio/wav",
    "mp4": "video/mp4",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "odttf": "application/vnd.openxmlformats-officedocument.obfuscatedFont",
    "fntdata": "application/x-fontdata",
}
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def content_types(names: list[str], macro: bool) -> bytes:
    exts = sorted({n.rsplit(".", 1)[-1].lower() for n in names if "." in n.rsplit("/", 1)[-1]})
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
           '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">']
    for e in exts:
        if e in DEFAULTS:
            out.append(f'<Default Extension="{e}" ContentType="{DEFAULTS[e]}"/>')
    for n in names:
        ct = (MACRO_MAIN if macro else MAIN).get(n)
        if ct is None:
            ct = next((c for pat, c in PARTS if re.fullmatch(pat, n)), None)
        if ct:
            out.append(f'<Override PartName="/{n}" ContentType="{ct}"/>')
    out.append("</Types>")
    return "".join(out).encode()


def package_rels(names: list[str]) -> bytes:
    rels = []
    main = next((n for n in MAIN if n in names), None)
    if main:
        rels.append((R + "/officeDocument", main))
    if "docProps/core.xml" in names:
        rels.append(("http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties", "docProps/core.xml"))
    if "docProps/app.xml" in names:
        rels.append((R + "/extended-properties", "docProps/app.xml"))
    body = "".join(f'<Relationship Id="rId{i + 1}" Type="{t}" Target="{n}"/>' for i, (t, n) in enumerate(rels))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + body + "</Relationships>").encode()


def is_zip_type(ext: str, head: bytes) -> bool:
    return ext in OOXML or ext in ODF or ext in ZIP_EXT or head[:4] == b"PK\x03\x04"


def recover(enc: Encrypted, out_path: str) -> Result:
    ext = os.path.splitext(enc.original_name)[1].lower()
    try:
        zf = zipfile.ZipFile(io.BytesIO(enc.data))
    except (zipfile.BadZipFile, OSError) as e:
        return Result("failed", f"the ZIP index was not found ({e})")
    ok: list[tuple[zipfile.ZipInfo, bytes]] = []
    lost: list[str] = []
    for info in zf.infolist():
        if info.is_dir():
            ok.append((info, b""))
            continue
        try:
            ok.append((info, zf.read(info)))
        except Exception:  # lost header, CRC error, bad data: the entry is gone
            lost.append(info.filename)
    if not any(d for _, d in ok):
        return Result("failed", "every entry of the file was inside the encrypted 150 KB")

    names = [i.filename for i, _ in ok]
    extra: list[tuple[str, bytes, int]] = []
    rebuilt = []
    if ext in OOXML or any(n in MAIN for n in names + lost):
        if "[Content_Types].xml" in lost:
            extra.append(("[Content_Types].xml", content_types(names, ext.endswith("m")), zipfile.ZIP_DEFLATED))
            rebuilt.append("[Content_Types].xml")
        if "_rels/.rels" in lost:
            extra.append(("_rels/.rels", package_rels(names), zipfile.ZIP_DEFLATED))
            rebuilt.append("_rels/.rels")
    if ext in ODF and "mimetype" in lost:
        extra.insert(0, ("mimetype", ODF[ext].encode(), zipfile.ZIP_STORED))
        rebuilt.append("mimetype")

    with zipfile.ZipFile(out_path, "w") as out:
        for name, data, method in extra[:1] if extra and extra[0][0] == "mimetype" else []:
            out.writestr(zipfile.ZipInfo(name), data, compress_type=method)
        for name, data, method in extra:
            if name != "mimetype":
                out.writestr(name, data, compress_type=method)
        for info, data in ok:
            info2 = zipfile.ZipInfo(info.filename, info.date_time)
            info2.external_attr = info.external_attr
            info2.compress_type = info.compress_type if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) else zipfile.ZIP_DEFLATED
            out.writestr(info2, data)
    outputs = [out_path]

    main_lost = [n for n in lost if n in MAIN or n in ("content.xml",)]
    if main_lost:
        # The document body is gone; also save its pictures and other files on their own.
        folder = os.path.splitext(out_path)[0] + " (surviving parts)"
        os.makedirs(folder, exist_ok=True)
        for info, data in ok:
            if info.is_dir() or not data:
                continue
            target = os.path.normpath(os.path.join(folder, *info.filename.split("/")))
            if not target.startswith(os.path.normpath(folder) + os.sep):
                continue  # refuse entries that would escape the folder
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(data)
        outputs.append(folder)

    total = len(ok) + len(lost)
    msg = f"{len(ok)} of {total} parts recovered"
    if rebuilt:
        msg += f"; rebuilt {', '.join(rebuilt)}"
    if main_lost:
        msg += f"; the main part ({', '.join(main_lost)}) was lost, so the surviving pictures and files were also saved in a folder"
        return Result("partial", msg, outputs)
    still_lost = [n for n in lost if n not in rebuilt]
    if still_lost:
        msg += f"; lost: {', '.join(still_lost[:8])}{' ...' if len(still_lost) > 8 else ''}. If the program asks to repair the file, say yes"
        return Result("partial", msg, outputs)
    if lost:
        return Result("partial", msg, outputs)
    return Result("recovered", msg, outputs)
