"""Recognise files encrypted by STOP/Djvu and split them into their parts.

STOP/Djvu leaves the first 5 bytes alone, encrypts the next 150 KB with
Salsa20, leaves the rest of the file as it was and appends a trailer:

    [5 plain bytes][153 600 encrypted bytes][untouched data][trailer]
    trailer = 256-byte encrypted key + 40-char personal ID + marker GUID

Without the attacker's key the first 150 KB cannot be decrypted, but the
untouched data can often be rebuilt into a working file.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MARKER = b"{36A698B9-D67C-4E07-BE82-0EC5B14B4DF5}"
PLAIN_HEAD = 5
ENCRYPTED = 153_600
LOST_END = PLAIN_HEAD + ENCRYPTED  # first byte that was never encrypted
KEY_LEN = 256
ID_LEN = 40
TRAILER = KEY_LEN + ID_LEN + len(MARKER)

_ID_RE = re.compile(rb"^[0-9A-Za-z]{%d}$" % ID_LEN)


class Trimmed:
    """A memory-mapped file seen without its trailer, for files too big to read into memory.
    Supports the bytes operations the handlers use: len, slicing, find, rfind."""

    def __init__(self, mm, n: int):
        self.mm, self.n = mm, n

    def __len__(self) -> int:
        return self.n

    def __getitem__(self, k):
        if isinstance(k, slice):
            s, e, st = k.indices(self.n)
            return self.mm[s:e] if st == 1 else self.mm[s:e:st]
        if k < 0:
            k += self.n
        if not 0 <= k < self.n:
            raise IndexError(k)
        return self.mm[k]

    def find(self, sub, start=0, end=None):
        return self.mm.find(sub, start, self.n if end is None else min(end, self.n))

    def rfind(self, sub, start=0, end=None):
        return self.mm.rfind(sub, start, self.n if end is None else min(end, self.n))


def write_range(f, data, start: int, end: int | None = None, chunk: int = 16 << 20) -> None:
    end = len(data) if end is None else end
    for p in range(start, end, chunk):
        f.write(data[p : min(end, p + chunk)])


@dataclass
class Encrypted:
    data: bytes  # the file without the trailer (or a Trimmed view of it)
    personal_id: str
    original_name: str

    @property
    def offline_key(self) -> bool:
        """IDs ending in 't1' were made with the built-in offline key."""
        return self.personal_id.endswith("t1")

    @property
    def head(self) -> bytes:
        return self.data[:PLAIN_HEAD]

    @property
    def recoverable(self) -> bool:
        return len(self.data) > LOST_END


@dataclass
class Result:
    status: str  # "recovered", "partial", "failed", "skipped"
    message: str
    outputs: list[str] = field(default_factory=list)


def original_name(name: str) -> str:
    """'plan.dwg.ygvb' -> 'plan.dwg'. The ransomware adds one extension."""
    base, dot, ext = name.rpartition(".")
    if dot and base and re.fullmatch(r"[A-Za-z0-9]{3,6}", ext):
        return base
    return name + ".recovered"


def read_tail(path: str) -> bytes:
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - TRAILER))
        return f.read()


def is_encrypted(path: str) -> bool:
    try:
        tail = read_tail(path)
    except OSError:
        return False
    return len(tail) == TRAILER and tail.endswith(MARKER)


def detect(data, name: str) -> Encrypted | None:
    """data: the whole encrypted file (bytes, or a Trimmed view of a memory map)."""
    n = len(data)
    if n < TRAILER + PLAIN_HEAD or data[n - len(MARKER) : n] != MARKER:
        return None
    pid = bytes(data[n - len(MARKER) - ID_LEN : n - len(MARKER)])
    pid_s = pid.decode("ascii", "replace") if _ID_RE.match(pid) else ""
    body = data[: n - TRAILER] if isinstance(data, bytes) else Trimmed(data.mm, n - TRAILER)
    return Encrypted(body, pid_s, original_name(name))
