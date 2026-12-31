"""Drop files or folders on the program (or run it and pick a folder).

Encrypted files are never changed. Rebuilt files go to a folder named
"Recovered files" next to them, together with a report.
"""
from __future__ import annotations

import mmap
import os
import sys
import time
import traceback

from . import __version__, carve, dwg, media, pdf, zipdoc
from .core import Encrypted, Result, Trimmed, detect, is_encrypted

OUT_DIR = "Recovered files"
IN_MEMORY_LIMIT = 2 << 30
EMSISOFT = "https://www.emsisoft.com/ransomware-decryption/stop-djvu/"


def handle(enc: Encrypted, out_path: str) -> Result:
    ext = os.path.splitext(enc.original_name)[1].lower()
    head = enc.head
    if not enc.recoverable:
        return Result("failed", "the file is smaller than 150 KB, so all of it was encrypted; only a decryptor can bring it back")
    big = isinstance(enc.data, Trimmed)
    if ext in media.MP4_EXT or head[4:5] == b"f":
        return media.recover_mp4(enc, out_path)
    if ext == ".mp3":
        return media.recover_mp3(enc, out_path)
    if big:
        return Result("skipped", "files over 2 GB are only supported for videos")
    if head.startswith(b"%PDF") or ext == ".pdf":
        return pdf.recover(enc, out_path)
    if head.startswith(b"AC10") or ext == ".dwg":
        return dwg.recover(enc, out_path)
    if zipdoc.is_zip_type(ext, head):
        return zipdoc.recover(enc, out_path)
    return carve.recover(enc, out_path)


def unique(path: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    k = 2
    while os.path.exists(f"{base} ({k}){ext}"):
        k += 1
    return f"{base} ({k}){ext}"


def collect(paths: list[str]) -> list[tuple[str, str]]:
    """(encrypted file, output folder) pairs."""
    jobs = []
    for p in paths:
        p = os.path.abspath(p.strip('"'))
        if os.path.isdir(p):
            root_out = os.path.join(p, OUT_DIR)
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = [d for d in dirnames if d != OUT_DIR]
                rel = os.path.relpath(dirpath, p)
                for fn in sorted(filenames):
                    f = os.path.join(dirpath, fn)
                    if is_encrypted(f):
                        jobs.append((f, os.path.normpath(os.path.join(root_out, rel))))
        elif os.path.isfile(p) and is_encrypted(p):
            jobs.append((p, os.path.join(os.path.dirname(p), OUT_DIR)))
    return jobs


def process(path: str, out_dir: str) -> tuple[Result, Encrypted | None]:
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if size <= IN_MEMORY_LIMIT:
            data = f.read()
            enc = detect(data, os.path.basename(path))
        else:
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            enc = detect(Trimmed(mm, size), os.path.basename(path))
    if enc is None:
        return Result("skipped", "not encrypted by STOP/Djvu"), None
    os.makedirs(out_dir, exist_ok=True)
    out_path = unique(os.path.join(out_dir, enc.original_name))
    try:
        return handle(enc, out_path), enc
    except MemoryError:
        return Result("failed", "not enough memory for this file"), enc
    except Exception as e:  # one bad file must not stop the rest
        return Result("failed", f"error: {e!r}\n{traceback.format_exc(limit=3)}"), enc


def pick_folder() -> list[str]:
    try:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        folder = filedialog.askdirectory(title="Choose the folder with the encrypted files (subfolders are included)")
        root.destroy()
        return [folder] if folder else []
    except Exception:
        p = input("Folder with the encrypted files: ").strip()
        return [p] if p else []


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    argv = sys.argv[1:] if argv is None else argv
    no_pause = "--no-pause" in argv
    paths = [a for a in argv if a != "--no-pause"]
    print(f"djvu-rescue {__version__}: recovers files damaged by the STOP/Djvu ransomware\n")
    if not paths:
        print("Tip: you can also drag files or folders onto djvu-rescue.exe.\n")
        paths = pick_folder()
    if not paths:
        print("Nothing chosen.")
        return _end(no_pause, 1)

    print("Looking for encrypted files...")
    jobs = collect(paths)
    if not jobs:
        print("No files encrypted by STOP/Djvu were found there. (The ransom note _readme.txt is not one.)")
        return _end(no_pause, 1)
    print(f"Found {len(jobs)} encrypted file(s). The originals are not changed.\n")

    counts = {"recovered": 0, "partial": 0, "failed": 0, "skipped": 0}
    report: dict[str, list[str]] = {}
    ids = set()
    t0 = time.time()
    for k, (path, out_dir) in enumerate(jobs, 1):
        name = os.path.basename(path)
        print(f"[{k}/{len(jobs)}] {name}", flush=True)
        res, enc = process(path, out_dir)
        if enc and enc.personal_id:
            ids.add(enc.personal_id)
        counts[res.status] = counts.get(res.status, 0) + 1
        label = {"recovered": "RECOVERED", "partial": "PARTLY RECOVERED", "failed": "NOT RECOVERED", "skipped": "SKIPPED"}[res.status]
        first_line = res.message.splitlines()[0] if res.message else ""
        print(f"    {label}: {first_line}")
        for o in res.outputs:
            print(f"    -> {o}")
        report.setdefault(out_dir.split(OUT_DIR)[0] + OUT_DIR, []).append(
            f"{label}: {path}\n    {res.message}\n" + "".join(f"    -> {o}\n" for o in res.outputs))

    offline = sorted(i for i in ids if i.endswith("t1"))
    summary = [
        f"djvu-rescue {__version__} report, {time.strftime('%Y-%m-%d %H:%M')}",
        f"{counts['recovered']} recovered, {counts['partial']} partly recovered, {counts['failed']} not recovered, "
        f"{counts['skipped']} skipped, in {time.time() - t0:.0f} s",
        "",
        "Personal IDs found in the files: " + (", ".join(sorted(ids)) or "none"),
    ]
    if offline:
        summary += ["",
                    "GOOD NEWS: at least one ID ends in 't1', which means an OFFLINE key was used.",
                    "Those files may be fully decryptable with Emsisoft's free STOP Djvu decryptor:",
                    "    " + EMSISOFT,
                    "Keep the encrypted files and try it before using anything recovered here."]
    else:
        summary += ["",
                    "These files were encrypted with an ONLINE key, which only the attackers have.",
                    "Keep the encrypted originals anyway: if the key is ever released, Emsisoft's free",
                    "decryptor will restore them completely: " + EMSISOFT]
    summary += ["", "Before restoring anything, clean the infected computer (this ransomware usually",
                "also installs a password stealer: change your passwords from a clean device).", ""]
    for folder, lines in report.items():
        try:
            os.makedirs(folder, exist_ok=True)
            with open(unique(os.path.join(folder, "recovery report.txt")), "w", encoding="utf-8") as f:
                f.write("\n".join(summary) + "\n" + "\n".join(lines))
        except OSError:
            pass
    print()
    print("\n".join(summary[:2] + summary[3:]))
    for folder in report:
        print(f"Recovered files and the report are in: {folder}")
    if os.name == "nt" and not no_pause and report:
        try:
            os.startfile(next(iter(report)))  # type: ignore[attr-defined]
        except OSError:
            pass
    return _end(no_pause, 0)


def _end(no_pause: bool, code: int) -> int:
    if not no_pause and getattr(sys, "frozen", False):
        try:
            input("\nPress Enter to close...")
        except EOFError:
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())
