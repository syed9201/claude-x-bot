"""Minimal compatibility shim for the removed Python stdlib `imghdr` module.

This project runs under Python 3.13, where `imghdr` is no longer shipped.
Several older third-party dependencies still import it at runtime. The
implementation below provides the small subset that Tweepy needs for image
format detection during import/requests.
"""

from __future__ import annotations

from pathlib import Path


def _read_signature(path: str | Path) -> bytes:
    with open(path, "rb") as image_file:
        return image_file.read(32)


def what(file: str | Path, h: bytes | None = None) -> str | None:
    """Return the image type for a file-like path or raw signature.

    This compatibility layer only needs to recognize a small subset of common
    formats so that older libraries importing `imghdr` keep working.
    """

    hdr = h if h is not None else _read_signature(file)

    if hdr.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if hdr.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if hdr.startswith(b"GIF87a") or hdr.startswith(b"GIF89a"):
        return "gif"
    if hdr.startswith(b"\x42\x4d"):
        return "bmp"
    if hdr.startswith(b"RIFF") and hdr[8:12] == b"WEBP":
        return "webp"
    return None
