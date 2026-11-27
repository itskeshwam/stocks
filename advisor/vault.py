"""Encrypted-at-rest storage for personal data.

On Windows the data is protected with DPAPI (bound to *your* Windows login, no password
needed for the scheduled alert job, unreadable by other users / copied files).
On other OSes it falls back to a 0600 file (used for tests / Linux / macOS).
"""
from __future__ import annotations
import ctypes
import json
import os
import tempfile
from pathlib import Path
from typing import Any

MAGIC = b"SAV1"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    buf = ctypes.create_string_buffer(data, len(data))
    inp = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def protect(data: bytes) -> bytes:
    if os.name == "nt":
        return MAGIC + b"W" + _dpapi(data, True)
    return MAGIC + b"P" + data


def unprotect(blob: bytes) -> bytes:
    if not blob.startswith(MAGIC):
        raise ValueError("not a vault file")
    kind, payload = blob[4:5], blob[5:]
    if kind == b"W":
        if os.name != "nt":
            raise OSError("This file was encrypted on Windows and can only be opened there")
        return _dpapi(payload, False)
    return payload


def write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(obj, separators=(",", ":"), default=str).encode()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(protect(raw))
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)  # atomic
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path: Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    return json.loads(unprotect(path.read_bytes()))
