"""Thin read-only/validation bridge into ../engine/ without rewriting core algorithms."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

from .config import NodeConfig
from .storage import NodeStorage

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"


def engine_available() -> bool:
    return (ENGINE_DIR / "wf" / "__init__.py").is_file()


def _ensure_engine_on_path() -> None:
    text = str(ENGINE_DIR)
    if text not in sys.path:
        sys.path.insert(0, text)


def run_validation(
    config: NodeConfig,
    storage: NodeStorage,
    *,
    target_version: str | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    checks.append({
        "name": "client-profile-lock",
        "ok": config.client_profile == "official",
        "detail": f"clientProfile={config.client_profile}",
    })

    baseline_ok = storage.baseline_ready()
    checks.append({
        "name": "baseline-cn",
        "ok": baseline_ok,
        "detail": "cn/ baseline ready" if baseline_ok else "cn/ baseline missing or incomplete (expected entities/)",
    })

    store_ok = storage.store_ready()
    checks.append({
        "name": "materialized-store",
        "ok": store_ok,
        "detail": "store/ initialized" if store_ok else "store/ not materialized yet (run deploy/scripts/init_node.py --materialize)",
    })

    eng_ok = engine_available()
    if eng_ok:
        try:
            _ensure_engine_on_path()
            importlib.import_module("wf")
            checks.append({"name": "python-engine", "ok": True, "detail": "wf package importable"})
        except Exception as exc:
            eng_ok = False
            checks.append({"name": "python-engine", "ok": False, "detail": f"wf import failed: {exc}"})
    else:
        checks.append({"name": "python-engine", "ok": False, "detail": "engine/wf package missing"})

    if target_version is not None:
        try:
            patch_info = storage.get_patch_manifest(target_version)
            manifest = patch_info["manifest"]
            checks.append({
                "name": "patch-manifest",
                "ok": manifest.get("schema") == 1 and manifest.get("targetVersion") == target_version,
                "detail": f"manifest verified for {target_version} ({len(manifest.get('archives') or [])} archive(s))",
            })
        except Exception as exc:
            checks.append({"name": "patch-manifest", "ok": False, "detail": str(exc)})

    all_ok = all(item["ok"] for item in checks)
    return {
        "ok": all_ok,
        "clientProfile": config.client_profile,
        "baseVersion": config.base_version,
        "targetVersion": target_version,
        "checks": checks,
    }
