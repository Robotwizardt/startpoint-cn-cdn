#!/usr/bin/env python3
"""Container entrypoint: bootstrap data dirs, wire optional content-sync mount, start node-api."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTENT_SYNC_MOUNT = Path("/server")


def main() -> int:
    env = os.environ.copy()
    data_root = env.get("WF_CDN_DATA_ROOT", "/data")

    init_script = ROOT / "deploy" / "scripts" / "init_node.py"
    result = subprocess.run(
        [sys.executable, str(init_script), "--data-root", data_root],
        env=env,
        check=False,
    )
    if result.returncode != 0:
        return result.returncode

    if not env.get("CONTENT_SYNC_SERVER_ROOT", "").strip():
        package_json = CONTENT_SYNC_MOUNT / "package.json"
        sync_engine = CONTENT_SYNC_MOUNT / "src" / "content" / "sync" / "engine.ts"
        if package_json.is_file() and sync_engine.is_file():
            env["CONTENT_SYNC_SERVER_ROOT"] = str(CONTENT_SYNC_MOUNT)

    run_script = ROOT / "deploy" / "scripts" / "run_node_api.py"
    os.execve(sys.executable, [sys.executable, str(run_script)], env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
