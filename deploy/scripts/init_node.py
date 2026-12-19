#!/usr/bin/env python3
"""Initialize external data-root directories for startpoint-cn-cdn without touching cn/."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
WRITABLE_SUBDIRS = ("store", "patches", "overlay", "releases", "clients")
WORK_SUBDIRS = ("work/studio-drafts", "work/studio-deliveries")


def init_node(data_root: Path, *, materialize: bool = False) -> int:
    data_root = data_root.resolve()
    cn_dir = data_root / "cn"
    if not cn_dir.is_dir() or not (cn_dir / "entities").is_dir():
        print(
            f"ERROR: place the read-only official CN 1.4.54 baseline at {cn_dir} first (expected entities/)",
            file=sys.stderr,
        )
        return 1

    for name in WRITABLE_SUBDIRS:
        (data_root / name).mkdir(parents=True, exist_ok=True)
    for name in WORK_SUBDIRS:
        (data_root / name).mkdir(parents=True, exist_ok=True)

    clients_manifest = data_root / "clients" / "clients-manifest.json"
    if not clients_manifest.exists():
        clients_manifest.write_text(
            json.dumps({"clients": {}}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print(f"Initialized writable directories under {data_root}: {', '.join(WRITABLE_SUBDIRS + WORK_SUBDIRS)}")

    if materialize:
        script = REPO_ROOT / "engine" / "wf_store_materialize.py"
        if not script.is_file():
            print(f"ERROR: materializer not found: {script}", file=sys.stderr)
            return 1
        cmd = [sys.executable, str(script), "--help"]
        print(f"NOTE: invoke engine/wf_store_materialize.py with your local profile/paths ({' '.join(cmd)})")
        result = subprocess.run(cmd, cwd=str(REPO_ROOT / "engine"), check=False)
        return result.returncode
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize external data root for startpoint-cn-cdn")
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--materialize", action="store_true", help="Show engine/wf_store_materialize.py usage")
    args = parser.parse_args()
    return init_node(args.data_root, materialize=args.materialize)


if __name__ == "__main__":
    raise SystemExit(main())
