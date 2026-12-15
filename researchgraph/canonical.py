"""Canonical JSON and hashing. Every fingerprint in the store is SHA-256 over canonical JSON bytes:
sorted keys, no insignificant whitespace, UTF-8, no NaN/Infinity. Strings are hashed exactly as stored
(no Unicode normalization), so a fingerprint changes if and only if the data changes."""
from __future__ import annotations

import hashlib
import json


def canonical_json(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(obj) -> str:
    """SHA-256 of the canonical JSON encoding of obj."""
    return sha256_hex(canonical_json(obj))


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
