# djvu-rescue

**Get files back after the STOP/Djvu ransomware**, on Windows 10 and 11.
Drag your encrypted files onto the program, and it rebuilds what can be rebuilt.
It's free, it works offline and it never changes your encrypted files.

> **It does not decrypt.** STOP/Djvu (the one that renames files to `photo.jpg.ygvb`,
> `report.pdf.djvu`, `plan.dwg.kiop` and so on, and leaves a `_readme.txt` note) encrypts
> only the **first 150 KB** of each file and leaves the rest untouched. Without the
> attackers' key that first part is gone. This tool rebuilds working files from **the rest**.
> For many large files that means almost everything; for files under 150 KB it means nothing.

## Try a real decryptor first

Open `_readme.txt` and find your **personal ID**. djvu-rescue also prints the ID it finds in your files.

* **The ID ends in `t1`:** your files were encrypted with an *offline key*, and they may be
  **fully decryptable**. Use Emsisoft's free STOP Djvu decryptor first:
  <https://www.emsisoft.com/ransomware-decryption/stop-djvu/>
* **Any other ID:** an *online key* was used. No one can decrypt these files today. Use
  djvu-rescue to save what can be saved, and **keep the encrypted files**: if the key is
  ever released, the Emsisoft decryptor will restore them completely.

Don't pay. Paying funds the attackers, and many victims who paid never got a working key.

## How to use it

1. Download **`djvu-rescue.exe`** from the [latest release](../../releases/latest).
2. Drag encrypted files, or whole folders, onto `djvu-rescue.exe`.
   You can also double-click it and choose a folder; subfolders are included.
3. The rebuilt files appear in a folder called **`Recovered files`** next to the
   originals, together with `recovery report.txt`, which says what happened to each file.

Windows may say *"Windows protected your PC"* because the program isn't code-signed.
Click **More info → Run anyway**. If you'd rather not, you can [run it from source](#run-from-source) instead.

## What it can rebuild

| Files | What you get back |
|---|---|
| **PDF** | Every page stored after the first 150 KB, in a valid PDF. Pages that were lost are replaced by a page saying so, so page numbers stay right. PDFs with compressed object streams (PDF 1.5+) are supported. |
| **Word, Excel, PowerPoint** (docx, xlsx, pptx and macro versions), **OpenDocument** (odt, ods, odp), **ZIP**, EPUB, APK… | Every part that starts after the first 150 KB. Missing package parts that are usually at the start (`[Content_Types].xml`, `_rels/.rels`, `mimetype`) are written anew. If the main text part was lost, the surviving pictures and files are also saved in a folder. |
| **Videos** (mp4, mov, m4v, 3gp, m4a) from phones and cameras | The whole video, playable again. Only the first second or so shows glitches. Videos over 2 GB are fine. |
| **MP3** | Everything after the first ~5–10 seconds. |
| **AutoCAD drawings** (DWG, AutoCAD 2000/LT 2000 format, "AC1015") | Lines, arcs, circles, polylines, splines, ellipses, hatches, text, multiline text, blocks and attributes, dimensions, layers, line types, text and dimension styles. The result is saved as **DWG and DXF**. Symbols whose definition was in the lost part are marked in red on the layer `RECOVERY_MISSING`. |
| **Text** (txt, csv, html, code, xml…) | All text after the first 150 KB. |
| **Anything else**, for example camera RAW (cr2, nef, arw…) or PSD | Pictures stored inside the file, such as the full-size JPEG preview in RAW photos, saved as separate images. |

### What it can't rebuild (yet)

* **Files smaller than ~150 KB**: all of their content was encrypted.
* **JPEG photos**: the picture's header and its top part are lost. Rebuilding the rest with
  the header of a healthy photo from the same camera is possible, and it's on the list.
* **DWG drawings in AutoCAD 2004 or newer format**, older Office files (doc, xls, ppt),
  databases, ISO images and similar files.
* **Videos whose index is at the start** ("fast start" videos, often ones downloaded from the
  web). Try [untrunc](https://github.com/anthwlock/untrunc) with a healthy video from the same source.

## After an attack

1. **Clean the computer before you restore anything.** STOP/Djvu usually comes from cracked
   software or "activators", and it often installs a password stealer too (commonly Vidar).
2. **Change your passwords** (email, banking, social media) from a clean device, and turn on
   two-factor sign-in.
3. **Keep the encrypted files** and the `_readme.txt` note, in case decryption becomes possible.
4. Restore from backups where you have them. Look for copies of files you sent by email or
   chat, and in cloud storage version history.

## Is it safe?

* It only **reads** the encrypted files. Everything it makes goes into a new `Recovered files` folder.
* It works entirely **offline** and doesn't connect to the internet.
* The source code is here, the Windows program is built from it by
  [GitHub Actions](.github/workflows/build.yml), and each release lists its SHA-256 checksum.

## Run from source

You need Python 3.10 or newer.

```
pip install -r requirements.txt
python djvu-rescue.py "C:\path\to\encrypted files"
```

To also get a `.dwg` copy of rebuilt drawings, put LibreDWG's `dxf2dwg` on your `PATH`.
Without it you get the `.dxf`, which AutoCAD opens and can *Save As* DWG.

Tests (they make sample files, encrypt them the way STOP/Djvu does and recover them):

```
python -m unittest -v
```

## How it works

STOP/Djvu keeps the first 5 bytes, encrypts the next 153,600 bytes with Salsa20, leaves
the rest of the file as it was, and appends 334 bytes: the encrypted key, the 40-character
personal ID and the marker `{36A698B9-D67C-4E07-BE82-0EC5B14B4DF5}`. djvu-rescue finds
files by that marker, not by their extension, so it works with every variant's extension.

Many file formats keep their index at the **end**, and the index points at the data:

* **PDF:** every object after 150 KB is read again. A new page tree, catalogue and
  cross-reference table are written, and page settings inherited from lost parent nodes are filled in.
* **ZIP/Office:** the central directory at the end lists every part and its position.
* **MP4/MOV:** the `moov` index at the end holds absolute sample offsets. A new `ftyp` and
  `mdat` header is written over the lost start.
* **DWG (R2000):** the object map near the end gives the position of each object. The objects
  are decoded one by one (bit-level, following the Open Design Specification), and a new
  drawing is written with [ezdxf](https://github.com/mozman/ezdxf). The text code page is
  guessed (Western, Arabic, Cyrillic, Greek), because it was stored in the lost header.

## License

MIT, see [LICENSE](LICENSE). The Windows program also includes
[ezdxf](https://github.com/mozman/ezdxf) (MIT) and [Pillow](https://python-pillow.org) (MIT-CMU),
and it ships the unmodified `dxf2dwg` and `dwg2dxf` programs from
[GNU LibreDWG](https://www.gnu.org/software/libredwg/) (GPL-3.0-or-later, source at
<https://github.com/LibreDWG/libredwg>) as separate programs, with their license. See
[THIRD-PARTY.md](THIRD-PARTY.md).

This project isn't affiliated with Emsisoft, Autodesk or anyone else named here.
