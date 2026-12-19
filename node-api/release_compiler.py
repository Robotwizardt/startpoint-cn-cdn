"""Compile a built patch overlay into a content-sync release bundle.

Thin orchestration layer: runs the existing startpoint-cn `runContentSync` in an
isolated temporary store/state, verifies the produced release manifest and
referenced objects byte-for-byte, then publishes an immutable
`releases/<version>/bundle.json` on this CDN node.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from .canonical_json import canonical_json_bytes, compute_release_digest, sha256_object
from .config import NodeConfig, parse_semver
from .storage import (
    COMPATIBLE_CLIENT_DEFAULT,
    PREFIXED_SHA256_RE,
    NodeStorage,
    StorageError,
    compare_semver,
    safe_resolve_child,
)

DEFAULT_SYNC_TIMEOUT_SECONDS = 900

RELEASE_MANIFEST_RE = re.compile(r"^releases/([0-9]+\.[0-9]+\.[0-9]+)-([a-f0-9]{64})/manifest\.json$")
CURRENT_POINTER_KEYS = {"schemaVersion", "assetVersion", "release"}
RELEASE_MANIFEST_KEYS = {
    "schemaVersion",
    "assetVersion",
    "runtimeSchemaVersion",
    "generatorVersion",
    "gameCalendarUtcOffsetMinutes",
    "releaseDigest",
    "tables",
    "catalog",
    "summary",
}
_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "NODE_OPTIONS",
)

SYNC_RUNNER_SCRIPT = r"""
const path = require("path");
const fs = require("fs");
const tsNode = require("ts-node");
const projectRoot = process.cwd();
tsNode.register({
  project: path.resolve(projectRoot, "tsconfig.json"),
  transpileOnly: true,
});
const { runContentSync } = require(path.resolve(projectRoot, "src/content/sync/engine.ts"));
const mode = process.env.WF_DLC_SYNC_MODE === "force" ? "force" : "normal";
runContentSync({ projectRoot, mode })
  .then((result) => {
    const resultPath = process.env.WF_DLC_SYNC_RESULT_PATH;
    if (resultPath) fs.writeFileSync(resultPath, JSON.stringify(result), "utf8");
    process.stdout.write(JSON.stringify(result));
  })
  .catch((error) => {
    const message = error && error.stack ? error.stack : String(error);
    process.stderr.write(message + "\n");
    process.exit(1);
  });
""".strip()


def _paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def _sync_checkout_problem(root: Path) -> str | None:
    for rel in (
        "package.json",
        "tsconfig.json",
        "src/content/sync/engine.ts",
        "node_modules/ts-node/package.json",
    ):
        if not (root / rel).is_file():
            return f"CONTENT_SYNC_SERVER_ROOT missing {rel}"
    return None


def _build_sync_env(
    config: NodeConfig,
    store_dir: Path,
    state_dir: Path,
    result_path: Path,
    mode: str,
) -> dict[str, str]:
    env = {key: os.environ[key] for key in _ENV_ALLOWLIST if key in os.environ}
    env["CDN_DIR"] = str(config.data_root)
    env["CONTENT_STORE_DIR"] = str(store_dir)
    env["CONTENT_STATE_DIR"] = str(state_dir)
    env["WF_DLC_SYNC_MODE"] = mode
    env["WF_DLC_SYNC_RESULT_PATH"] = str(result_path)
    calendar_offset = os.environ.get("GAME_CALENDAR_UTC_OFFSET_MINUTES")
    if calendar_offset is not None and calendar_offset.strip() != "":
        env["GAME_CALENDAR_UTC_OFFSET_MINUTES"] = calendar_offset
    return env


def run_content_sync_subprocess(
    *,
    config: NodeConfig,
    store_dir: Path,
    state_dir: Path,
    target_version: str,
    mode: str,
    result_path: Path,
    timeout_seconds: int = DEFAULT_SYNC_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    root = config.content_sync_server_root
    if root is None:
        raise StorageError("CONTENT_SYNC_SERVER_ROOT is not configured", "CONTENT_SYNC_NOT_CONFIGURED", 503)
    problem = _sync_checkout_problem(root)
    if problem is not None:
        raise StorageError(problem, "CONTENT_SYNC_UNAVAILABLE", 503)
    node = shutil.which("node")
    if node is None:
        raise StorageError("node executable not found in PATH", "NODE_NOT_FOUND", 503)
    env = _build_sync_env(config, store_dir, state_dir, result_path, mode)
    try:
        proc = subprocess.run(
            [node, "-e", SYNC_RUNNER_SCRIPT],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise StorageError(
            f"content sync timed out after {timeout_seconds}s",
            "CONTENT_SYNC_TIMEOUT",
            504,
        ) from exc
    except OSError as exc:
        raise StorageError(f"content sync failed to start: {exc}", "CONTENT_SYNC_FAILED", 500) from exc
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-4000:]
        raise StorageError(
            f"content sync failed (exit {proc.returncode}): {tail}",
            "CONTENT_SYNC_FAILED",
            500,
        )
    parsed: Any = None
    if result_path.is_file():
        try:
            parsed = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StorageError(
                f"content sync result file is invalid: {exc}",
                "CONTENT_SYNC_FAILED",
                500,
            ) from exc
    else:
        stdout = (proc.stdout or "").strip()
        if not stdout:
            raise StorageError("content sync produced no output", "CONTENT_SYNC_FAILED", 500)
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError:
            try:
                parsed = json.loads(stdout.splitlines()[-1])
            except (IndexError, json.JSONDecodeError) as exc:
                raise StorageError(
                    f"content sync returned invalid JSON: {stdout[-1000:]}",
                    "CONTENT_SYNC_FAILED",
                    500,
                ) from exc
    if not isinstance(parsed, dict):
        raise StorageError("content sync returned a non-object result", "CONTENT_SYNC_FAILED", 500)
    return parsed


def _load_synced_release(
    store_dir: Path,
    state_dir: Path,
    target_version: str,
    expected_digest: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    current_path = safe_resolve_child(state_dir, "current.json", must_exist=True)
    current_raw = current_path.read_bytes()
    try:
        pointer = json.loads(current_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StorageError(f"synced current.json is invalid JSON: {exc}", "CONTENT_SYNC_INVALID_STORE", 500) from exc
    if not isinstance(pointer, dict) or set(pointer.keys()) != CURRENT_POINTER_KEYS:
        raise StorageError("synced current.json has unexpected shape", "CONTENT_SYNC_INVALID_STORE", 500)
    if current_raw != canonical_json_bytes(pointer):
        raise StorageError("synced current.json is not canonical JSON", "CONTENT_SYNC_INVALID_STORE", 500)
    if pointer.get("schemaVersion") != 1 or pointer.get("assetVersion") != target_version:
        raise StorageError(
            "synced current.json version mismatch",
            "VERSION_MISMATCH",
            409,
        )
    release_rel = pointer.get("release")
    if not isinstance(release_rel, str):
        raise StorageError("synced current.json has invalid release path", "CONTENT_SYNC_INVALID_STORE", 500)
    match = RELEASE_MANIFEST_RE.match(release_rel)
    if match is None or match.group(1) != target_version:
        raise StorageError(
            "synced current.json release path does not match targetVersion",
            "CONTENT_SYNC_INVALID_STORE",
            500,
        )
    manifest_path = safe_resolve_child(store_dir, release_rel, must_exist=True)
    manifest_raw = manifest_path.read_bytes()
    try:
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StorageError(f"synced release manifest is invalid JSON: {exc}", "CONTENT_SYNC_INVALID_STORE", 500) from exc
    if not isinstance(manifest, dict) or set(manifest.keys()) != RELEASE_MANIFEST_KEYS:
        raise StorageError("synced release manifest has unexpected shape", "CONTENT_SYNC_INVALID_STORE", 500)
    if manifest_raw != canonical_json_bytes(manifest):
        raise StorageError("synced release manifest is not canonical JSON", "CONTENT_SYNC_INVALID_STORE", 500)
    if manifest.get("assetVersion") != target_version:
        raise StorageError("synced release manifest assetVersion mismatch", "VERSION_MISMATCH", 409)
    if manifest.get("releaseDigest") != f"sha256:{match.group(2)}":
        raise StorageError("synced release manifest path digest mismatch", "DIGEST_MISMATCH", 409)
    computed = compute_release_digest(manifest)
    if manifest.get("releaseDigest") != computed:
        raise StorageError("synced release manifest releaseDigest mismatch", "DIGEST_MISMATCH", 409)
    if computed != expected_digest:
        raise StorageError(
            "synced release manifest releaseDigest does not match content sync result",
            "DIGEST_MISMATCH",
            409,
        )

    tables = manifest.get("tables")
    if not isinstance(tables, dict):
        raise StorageError("synced release manifest tables must be an object", "CONTENT_SYNC_INVALID_STORE", 500)
    digests: set[str] = set()
    for name, ref in [("catalog", manifest.get("catalog")), ("summary", manifest.get("summary"))]:
        if not isinstance(ref, dict) or not isinstance(ref.get("object"), str):
            raise StorageError(
                f"synced release manifest {name} reference is invalid",
                "CONTENT_SYNC_INVALID_STORE",
                500,
            )
        digests.add(ref["object"])
    for table_name, ref in tables.items():
        if not isinstance(ref, dict) or not isinstance(ref.get("object"), str):
            raise StorageError(
                f"synced release manifest table {table_name!r} reference is invalid",
                "CONTENT_SYNC_INVALID_STORE",
                500,
            )
        digests.add(ref["object"])
    for digest in sorted(digests):
        if not PREFIXED_SHA256_RE.match(digest):
            raise StorageError(f"invalid object digest in synced manifest: {digest}", "CONTENT_SYNC_INVALID_STORE", 500)

    objects: dict[str, Any] = {}
    for digest in sorted(digests):
        object_rel = f"objects/{digest[len('sha256:'):]}.json"
        object_path = safe_resolve_child(store_dir, object_rel, must_exist=True)
        object_raw = object_path.read_bytes()
        try:
            value = json.loads(object_raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StorageError(
                f"synced object {digest} is invalid JSON: {exc}",
                "CONTENT_SYNC_INVALID_STORE",
                500,
            ) from exc
        if object_raw != canonical_json_bytes(value):
            raise StorageError(f"synced object {digest} is not canonical JSON", "CONTENT_SYNC_INVALID_STORE", 500)
        if sha256_object(value) != digest:
            raise StorageError(f"synced object digest mismatch: {digest}", "DIGEST_MISMATCH", 409)
        objects[digest] = value
    return manifest, objects


def compile_release(
    config: NodeConfig,
    storage: NodeStorage,
    payload: dict[str, Any],
    *,
    sync_runner: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if payload.get("clientProfile", "official") != "official":
        raise StorageError("only clientProfile='official' is allowed", "CLIENT_PROFILE_LOCKED", 400)
    target_version = str(payload.get("targetVersion", ""))
    parse_semver(target_version, "targetVersion")
    compatible_client = str(payload.get("compatibleClient", COMPATIBLE_CLIENT_DEFAULT))
    if compatible_client != COMPATIBLE_CLIENT_DEFAULT:
        raise StorageError(
            f"compatibleClient must be '{COMPATIBLE_CLIENT_DEFAULT}' for unmodified CN clients",
            "UNSUPPORTED_CLIENT",
            400,
        )
    mode = str(payload.get("mode", "normal"))
    if mode not in {"normal", "force"}:
        raise StorageError("mode must be 'normal' or 'force'", "INVALID_MODE", 400)

    if config.content_sync_server_root is None:
        raise StorageError(
            "CONTENT_SYNC_SERVER_ROOT is not configured; /releases/compile is unavailable",
            "CONTENT_SYNC_NOT_CONFIGURED",
            503,
        )
    problem = _sync_checkout_problem(config.content_sync_server_root)
    if problem is not None:
        raise StorageError(problem, "CONTENT_SYNC_UNAVAILABLE", 503)
    if not storage.baseline_ready():
        raise StorageError("cn/ baseline is missing or incomplete", "BASELINE_NOT_READY", 409)

    latest = storage.latest_disk_version()
    comparison = compare_semver(target_version, latest)
    if comparison < 0:
        raise StorageError(
            f"targetVersion {target_version} is lower than latest built patch {latest}",
            "VERSION_NOT_MONOTONIC",
            409,
        )
    if comparison > 0:
        raise StorageError(
            f"patch {target_version} must be built before compiling (latest built is {latest})",
            "PATCH_NOT_BUILT",
            409,
        )
    patch_info = storage.get_patch_manifest(target_version)
    patch_manifest = patch_info["manifest"]
    if str(patch_manifest.get("compatibleClient", COMPATIBLE_CLIENT_DEFAULT)) != COMPATIBLE_CLIENT_DEFAULT:
        raise StorageError(
            f"compatibleClient must be '{COMPATIBLE_CLIENT_DEFAULT}' for unmodified CN clients",
            "UNSUPPORTED_CLIENT",
            400,
        )
    if patch_info["hasReleaseBundle"]:
        raise StorageError(
            f"release bundle already exists for {target_version}; versions are immutable",
            "RELEASE_BUNDLE_EXISTS",
            409,
        )
    if config.data_root.name.lower() == "cn":
        raise StorageError(
            "WF_CDN_DATA_ROOT basename must not be 'cn' (CDN_DIR semantics)",
            "INVALID_DATA_ROOT",
            500,
        )

    runner = sync_runner or run_content_sync_subprocess
    with tempfile.TemporaryDirectory(prefix="wf-dlc-compile-") as tmp:
        tmp_path = Path(tmp).resolve()
        if _paths_overlap(tmp_path, config.data_root.resolve()):
            raise StorageError(
                "temporary compile directory must be outside WF_CDN_DATA_ROOT",
                "UNSAFE_TEMP_DIR",
                500,
            )
        store_dir = tmp_path / "store"
        state_dir = tmp_path / "state"
        result_path = tmp_path / "sync-result.json"
        store_dir.mkdir()
        state_dir.mkdir()
        sync_result = runner(
            config=config,
            store_dir=store_dir,
            state_dir=state_dir,
            target_version=target_version,
            mode=mode,
            result_path=result_path,
        )
        if not isinstance(sync_result, dict):
            raise StorageError("content sync returned an invalid result", "CONTENT_SYNC_FAILED", 500)
        if sync_result.get("status") != "synchronized":
            raise StorageError(
                "content sync did not synchronize "
                f"(status={sync_result.get('status')!r}, reason={sync_result.get('reason')!r})",
                "CONTENT_SYNC_FAILED",
                500,
            )
        if sync_result.get("targetVersion") != target_version:
            raise StorageError(
                f"content sync produced version {sync_result.get('targetVersion')!r} instead of {target_version}",
                "VERSION_MISMATCH",
                409,
            )
        sync_digest = sync_result.get("releaseDigest")
        if not isinstance(sync_digest, str) or not PREFIXED_SHA256_RE.match(sync_digest):
            raise StorageError("content sync returned an invalid releaseDigest", "CONTENT_SYNC_FAILED", 500)
        manifest, objects = _load_synced_release(store_dir, state_dir, target_version, sync_digest)

    release_bundle = {"manifest": manifest, "objects": objects}
    artifact = storage.publish_compiled_bundle(
        target_version,
        release_bundle,
        patch_manifest_sha256=patch_info["manifestSha256"],
    )
    artifact["syncStatus"] = str(sync_result.get("status"))
    artifact["syncReason"] = str(sync_result.get("reason", ""))
    return artifact
