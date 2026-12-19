"""Thin read-only/validation bridge into ../engine/ without rewriting core algorithms."""
from __future__ import annotations

import importlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from .config import NodeConfig
from .storage import NodeStorage

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"


def engine_available() -> bool:
    return (ENGINE_DIR / "wf" / "__init__.py").is_file()


def content_sync_available(config: NodeConfig) -> bool:
    root = config.content_sync_server_root
    if root is None:
        return False
    required = (
        "package.json",
        "tsconfig.json",
        "src/content/sync/engine.ts",
        "node_modules/ts-node/package.json",
    )
    return all((root / rel).is_file() for rel in required)


def _ensure_engine_on_path() -> None:
    text = str(ENGINE_DIR)
    if text not in sys.path:
        sys.path.insert(0, text)


def _paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def _bundle_cache_dir(config: NodeConfig) -> Path:
    candidate = (Path(tempfile.gettempdir()) / "wf-dlc-node-bundle-index-cache").resolve()
    engine_root = ENGINE_DIR.resolve()
    data_root = config.data_root.resolve()
    if _paths_overlap(candidate, engine_root) or _paths_overlap(candidate, data_root):
        raise ValueError("bundle-check cache directory must be outside repository and data root")
    return candidate


def _wfx_gate_check() -> tuple[dict[str, Any], dict[str, Any]]:
    advisory = {
        "name": "official-provides-evidence",
        "ok": False,
        "detail": (
            "client_profiles.json official profile has no provides evidence; "
            "wf.caps.profiles.resolve_client refuses it (fail-closed, evidence not fabricated)"
        ),
    }
    try:
        _ensure_engine_on_path()
        caps_profiles = importlib.import_module("wf.caps.profiles")
        try:
            caps_profiles.resolve_client(client_profile="official")
        except ValueError as exc:
            message = str(exc)
            if "没有 provides 证据" in message:
                return {
                    "name": "wfx-gate",
                    "ok": False,
                    "detail": (
                        "wf.caps.profiles.resolve_client('official') refused: "
                        f"{message} (fail-closed, provides evidence not fabricated)"
                    ),
                }, advisory
            return {
                "name": "wfx-gate",
                "ok": False,
                "detail": f"wf.caps.profiles.resolve_client('official') failed: {message}",
            }, advisory
        return {
            "name": "wfx-gate",
            "ok": True,
            "detail": "official profile resolved with provides evidence",
        }, advisory
    except Exception as exc:
        return {
            "name": "wfx-gate",
            "ok": False,
            "detail": f"wfx_gate profile check failed: {exc}",
        }, advisory


def _bundle_check_check(
    config: NodeConfig,
    storage: NodeStorage,
    target_version: str | None,
) -> dict[str, Any]:
    apk_path = config.bundle_check_apk_path
    if apk_path is None:
        return {
            "name": "bundle-check",
            "ok": True,
            "detail": "skipped: BUNDLE_CHECK_APK_PATH not configured (optional)",
        }
    if target_version is None:
        return {
            "name": "bundle-check",
            "ok": False,
            "detail": "BUNDLE_CHECK_APK_PATH configured but targetVersion not provided",
        }
    if not apk_path.is_file():
        return {
            "name": "bundle-check",
            "ok": False,
            "detail": f"APK not found: {apk_path.name}",
        }
    try:
        _ensure_engine_on_path()
        bundle_keys = importlib.import_module("wf.studio.bundle_keys")
        patch_info = storage.get_patch_manifest(target_version)
        manifest = patch_info["manifest"]
        patch_dir = (config.patches_dir / target_version).resolve()
        if patch_dir.parent != config.patches_dir.resolve():
            raise ValueError("invalid patch directory")
        zips: list[Path] = []
        for archive in manifest.get("archives") or []:
            rel = archive.get("relativePath")
            if not isinstance(rel, str):
                raise ValueError("patch manifest contains invalid archive entry")
            candidate = (patch_dir / rel).resolve()
            if patch_dir not in candidate.parents:
                raise ValueError(f"archive path escapes patch directory: {rel}")
            if not candidate.is_file():
                raise ValueError(f"archive missing on disk: {rel}")
            zips.append(candidate)
        if not zips:
            return {
                "name": "bundle-check",
                "ok": False,
                "detail": f"patch {target_version} has no archives to check",
            }
        report = bundle_keys.check_bundle_keys(
            [apk_path],
            zips=zips,
            cache_dir=_bundle_cache_dir(config),
        )
        status = report.get("status")
        if status == "ok":
            return {
                "name": "bundle-check",
                "ok": True,
                "detail": (
                    f"bundle-check ok for {target_version} "
                    f"({len(report.get('tables') or [])} table(s), apk={apk_path.name})"
                ),
            }
        if status == "collision":
            collisions = [item for item in report.get("tables") or [] if item.get("collisions")]
            return {
                "name": "bundle-check",
                "ok": False,
                "detail": (
                    "bundle-check collision (C7051 risk): "
                    f"{json.dumps(collisions, ensure_ascii=False)[:400]}"
                ),
            }
        return {
            "name": "bundle-check",
            "ok": False,
            "detail": f"bundle-check {status}: {report.get('reason', 'unknown')}",
        }
    except Exception as exc:
        return {
            "name": "bundle-check",
            "ok": False,
            "detail": f"bundle-check failed: {exc}",
        }


def run_validation(
    config: NodeConfig,
    storage: NodeStorage,
    *,
    target_version: str | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    advisories: list[dict[str, Any]] = []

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

    sync_ok = content_sync_available(config)
    checks.append({
        "name": "content-sync",
        "ok": sync_ok,
        "detail": (
            f"content sync checkout ready: {config.content_sync_server_root.name}"
            if sync_ok
            else "CONTENT_SYNC_SERVER_ROOT not configured or checkout incomplete (/releases/compile unavailable)"
        ),
    })

    wfx_check, wfx_advisory = _wfx_gate_check()
    checks.append(wfx_check)
    advisories.append(wfx_advisory)

    if config.bundle_check_apk_path is not None:
        checks.append(_bundle_check_check(config, storage, target_version))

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
        "advisories": advisories,
    }
