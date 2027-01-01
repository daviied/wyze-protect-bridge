"""Clears the executable-stack flag of ONNX Runtime 1.14.1. New Linux systems refuse to load it."""

import struct
import sys
from pathlib import Path

for path in Path(sys.argv[1]).rglob("onnxruntime_pybind11_state*.so"):
    data = bytearray(path.read_bytes())
    offset, = struct.unpack_from("<Q", data, 32)
    size, count = struct.unpack_from("<HH", data, 54)
    for i in range(offset, offset + size * count, size):
        kind, flags = struct.unpack_from("<II", data, i)
        if kind == 0x6474E551 and flags & 1:
            struct.pack_into("<I", data, i + 4, flags & ~1)
            path.write_bytes(data)
            print(f"Cleared {path.name}")
