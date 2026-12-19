"""Canonical JSON encoder aligned with startpoint-cn src/content/sync/canonical-json.ts."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any


def _validate_json_value(value: Any, path: str = "$") -> None:
    if value is None or isinstance(value, (bool, str)):
        return
    if isinstance(value, int):
        if abs(value) > 9007199254740991:
            raise ValueError(f"{path} integer exceeds JS safe integer range")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} float must be finite")
        return
    if isinstance(value, list):
        for idx, item in enumerate(value):
            _validate_json_value(item, f"{path}[{idx}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} object key must be string")
            _validate_json_value(item, f"{path}.{key}")
        return
    raise ValueError(f"{path} unsupported JSON type: {type(value).__name__}")


def _utf16_sort_key(text: str) -> bytes:
    """Match JS Array.prototype.sort() UTF-16 code unit ordering."""
    return text.encode("utf-16-be")


def _encode(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value, allow_nan=False)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(_encode(item) for item in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value.keys(), key=_utf16_sort_key)
        return "{" + ",".join(
            json.dumps(k, ensure_ascii=False) + ":" + _encode(value[k]) for k in keys
        ) + "}"
    raise ValueError(f"unsupported JSON value: {type(value).__name__}")


def canonical_json_bytes(value: Any) -> bytes:
    _validate_json_value(value)
    return (_encode(value) + "\n").encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_object(value_or_bytes: Any) -> str:
    raw = value_or_bytes if isinstance(value_or_bytes, (bytes, bytearray)) else canonical_json_bytes(value_or_bytes)
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def compute_release_digest(manifest_without_digest: dict[str, Any]) -> str:
    body = {k: v for k, v in manifest_without_digest.items() if k != "releaseDigest"}
    return sha256_object(body)
