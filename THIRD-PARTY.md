# Third-party software in the Windows release

`djvu-rescue.exe` is built with [PyInstaller](https://pyinstaller.org) (GPL-2.0 with the
bootloader exception, which allows this use) and contains:

| Component | License | Source |
|---|---|---|
| Python | PSF License | https://www.python.org |
| ezdxf | MIT | https://github.com/mozman/ezdxf |
| Pillow | MIT-CMU | https://github.com/python-pillow/Pillow |
| GNU LibreDWG `dxf2dwg.exe`, `dwg2dxf.exe` and their DLLs, version 0.15.9688, unmodified | GPL-3.0-or-later | https://github.com/LibreDWG/libredwg (release 0.15.9688) |

LibreDWG's programs are separate executables that djvu-rescue runs to turn a rebuilt DXF
drawing into a DWG. They are shipped unmodified, together with the GPL text
(`libredwg/COPYING.txt` inside the program), and their complete source code is available
at the link above.
