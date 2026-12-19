"""One value from a GGUF file's metadata, read from its header without loading the model: the engines whose model
files are GGUF (llama.cpp, Strata) name their architecture with it (Engine.architecture).

The header is the magic `GGUF`, a version, the tensor and key counts, then the keys in order, each a string, a type and
a value. The reader walks the keys until it finds the one asked for; `general.architecture` is the first in files that
llama.cpp writes. Version 1 counted in 32 bits, later versions in 64."""
import struct
from pathlib import Path

# GGUF value types with a fixed size: type -> struct format
_FIXED = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
_STRING, _ARRAY = 8, 9


class NotGGUF(ValueError):
    """The file is not GGUF, or its header ends early."""


class _Reader:
    def __init__(self, f, path, count: str):
        self.f, self.path, self.count = f, path, count

    def read(self, fmt: str):
        n = struct.calcsize("<" + fmt)
        b = self.f.read(n)
        if len(b) < n:
            raise NotGGUF(f"{self.path}: the GGUF header ends early")
        return struct.unpack("<" + fmt, b)[0]

    def string(self) -> str:
        n = self.read(self.count)
        b = self.f.read(n)
        if len(b) < n:
            raise NotGGUF(f"{self.path}: the GGUF header ends early")
        return b.decode("utf-8", errors="replace")

    def value(self, kind: int, keep: bool):
        """The value of a key of type `kind`; read past it when not `keep`."""
        if kind in _FIXED:
            return self.read(_FIXED[kind])
        if kind == _STRING:
            return self.string()
        if kind == _ARRAY:
            item, n = self.read("I"), self.read(self.count)
            if not keep and item in _FIXED:
                self.f.seek(n * struct.calcsize("<" + _FIXED[item]), 1)
                return None
            return [self.value(item, keep) for _ in range(n)]
        raise NotGGUF(f"{self.path}: unknown GGUF value type {kind}")


def value(path, key: str):
    """The value of metadata `key` in the GGUF file at `path`, or None when the file has no such key."""
    path = Path(path)
    with open(path, "rb") as f:
        if f.read(4) != b"GGUF":
            raise NotGGUF(f"{path}: not a GGUF file")
        r = _Reader(f, path, "I")
        version = r.read("I")
        r.count = "I" if version == 1 else "Q"
        r.read(r.count)            # tensors
        for _ in range(r.read(r.count)):
            name = r.string()
            kind = r.read("I")
            found = r.value(kind, name == key)
            if name == key:
                return found
    return None
