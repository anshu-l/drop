"""File-name cleaning (NFR-13, FR-12).

Rules:
- Normalise to NFC (Android sends NFC; macOS APFS stores names as given and compares normalisation-insensitively).
- Remove path separators (/ and \\), ':' (shown as '/' in Finder), NUL and other control characters.
- Remove bidi override/isolate characters that can disguise an extension (e.g. 'gpj.exe' tricks).
- Keep emoji (including ZWJ sequences and variation selectors) and non-Latin text such as Hindi.
- No leading dots (no hidden files, no '.' or '..'), no leading/trailing spaces, no trailing dots.
- At most 255 bytes of UTF-8 (APFS limit), keeping the extension and leaving room for ' (NNN)'.
"""

from __future__ import annotations

import unicodedata

MAX_NAME_BYTES = 255
SUFFIX_ROOM = len(" (9999)")
MAX_EXT_BYTES = 32

_BIDI = {chr(c) for c in (0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069, 0x200E, 0x200F, 0x061C)}
_REPLACE = {"/": "_", "\\": "_", ":": "_"}
# Format characters (category Cf) we keep because emoji and Indic scripts need them.
_KEEP_CF = {"‍", "‌", "️", "︎"}


def _clean_chars(name: str) -> str:
    out = []
    for ch in name:
        if ch in _REPLACE:
            out.append(_REPLACE[ch])
            continue
        if ch in _BIDI:
            continue
        cat = unicodedata.category(ch)
        if cat == "Cc":
            continue
        if cat == "Cf" and ch not in _KEEP_CF:
            continue
        if cat in ("Zl", "Zp"):
            out.append(" ")
            continue
        out.append(ch)
    return "".join(out)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    cut = encoded[:max_bytes]
    # Drop a partial multi-byte sequence at the end.
    text = cut.decode("utf-8", errors="ignore")
    # Do not leave a dangling ZWJ/variation selector.
    return text.rstrip("‍️︎")


def split_ext(name: str) -> tuple[str, str]:
    dot = name.rfind(".")
    if dot <= 0:
        return name, ""
    ext = name[dot:]
    if len(ext.encode("utf-8")) > MAX_EXT_BYTES or " " in ext or len(ext) == 1:
        return name, ""
    return name[:dot], ext


def sanitize_name(raw: str | None, fallback: str = "file") -> str:
    name = unicodedata.normalize("NFC", raw or "")
    # Leading path junk ("../../", "/", "\\", "./") is dropped before separators become "_".
    name = name.lstrip("./\\ ")
    name = _clean_chars(name)
    # Collapse whitespace runs (tabs/newlines were removed as control chars).
    name = " ".join(name.split())
    name = name.lstrip(". ").rstrip(". ")
    if not name:
        name = fallback
    stem, ext = split_ext(name)
    stem = stem.rstrip(". ") or fallback
    budget = MAX_NAME_BYTES - SUFFIX_ROOM - len(ext.encode("utf-8"))
    stem = _truncate_utf8(stem, budget).rstrip(" ") or fallback
    return stem + ext


def numbered(name: str, n: int) -> str:
    """'IMG_001.jpg', 2 -> 'IMG_001 (2).jpg'."""
    if n <= 1:
        return name
    stem, ext = split_ext(name)
    return f"{stem} ({n}){ext}"
