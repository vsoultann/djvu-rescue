**Recovers files damaged by the STOP/Djvu ransomware** (files renamed to `.ygvb`, `.djvu`,
`.kiop` and many other extensions, with a `_readme.txt` note). It doesn't decrypt: it rebuilds
files from the part the ransomware leaves untouched. Read the [README](https://github.com/vsoultann/djvu-rescue#readme) first.

**How to use:** download `djvu-rescue.exe` and drag encrypted files or folders onto it.
The results go to a `Recovered files` folder next to them. Windows 10 and 11, 64-bit;
nothing to install, and it works offline.

If your personal ID ends in `t1`, try [Emsisoft's free decryptor](https://www.emsisoft.com/ransomware-decryption/stop-djvu/) first.

Windows SmartScreen may warn about an unsigned program: **More info → Run anyway**.
Compare the file's SHA-256 with `djvu-rescue.exe.sha256`.
