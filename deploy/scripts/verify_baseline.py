#!/usr/bin/env python3
"""Read-only verification for the external official CN 1.4.54 CDN baseline (cn/)."""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

REQUIRED_DIRS = ("entities",)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def verify_baseline(data_root: Path, sha256_manifest: Path | None = None) -> int:
    cn_dir = data_root / "cn"
    if not cn_dir.is_dir():
        print(f"ERROR: baseline directory missing: {cn_dir}", file=sys.stderr)
        return 1
    for required in REQUIRED_DIRS:
        if not (cn_dir / required).is_dir():
            print(f"ERROR: required baseline subdirectory missing: {cn_dir / required}", file=sys.stderr)
            return 1

    file_count = 0
    total_bytes = 0
    for root, _dirs, files in os.walk(cn_dir):
        for name in files:
            p = Path(root) / name
            if p.is_symlink():
                print(f"ERROR: unexpected symlink in cn/: {p}", file=sys.stderr)
                return 1
            file_count += 1
            total_bytes += p.stat().st_size

    print(f"cn/ layout OK: {file_count} files, {total_bytes} bytes")

    if sha256_manifest is not None:
        if not sha256_manifest.is_file():
            print(f"ERROR: sha256 manifest not found: {sha256_manifest}", file=sys.stderr)
            return 1
        checked = 0
        mismatches = 0
        for line in sha256_manifest.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            expected, rel = line.split("  ", 1)
            if rel.startswith("./"):
                rel = rel[2:]
            target = cn_dir / rel
            if not target.is_file():
                print(f"MISSING: {rel}", file=sys.stderr)
                mismatches += 1
                continue
            actual = sha256_file(target)
            if actual != expected:
                print(f"MISMATCH: {rel} ({actual} != {expected})", file=sys.stderr)
                mismatches += 1
            checked += 1
        if mismatches:
            print(f"FAILED: {mismatches} error(s) out of {checked} checked", file=sys.stderr)
            return 1
        print(f"SHA-256 manifest verified: {checked}/{checked} OK")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify read-only official cn/ CDN baseline")
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--sha256-file", type=Path, default=None)
    args = parser.parse_args()
    return verify_baseline(args.data_root.resolve(), args.sha256_file)


if __name__ == "__main__":
    raise SystemExit(main())
