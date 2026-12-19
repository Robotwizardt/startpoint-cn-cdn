"""Filesystem storage, overlay promotion, clients listing, and release bundles."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .canonical_json import canonical_json_bytes, compute_release_digest, sha256_bytes, sha256_object
from .config import CONTRACT_VERSION, NodeConfig, parse_semver

SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
PREFIXED_SHA256_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
COMPATIBLE_CLIENT_DEFAULT = "CN 1.8.1"
ALLOWED_LAYERS = {"common", "medium", "android"}


class StorageError(ValueError):
    def __init__(self, message: str, code: str = "STORAGE_ERROR", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def safe_resolve_child(base: Path, relative_path: str, *, must_exist: bool = False) -> Path:
    if not isinstance(relative_path, str) or not relative_path or "\x00" in relative_path:
        raise StorageError("invalid relative path", "INVALID_PATH")
    if relative_path.startswith("/") or "\\" in relative_path:
        raise StorageError("relative path must use forward slashes and stay relative", "INVALID_PATH")
    parts = relative_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise StorageError("relative path contains forbidden segment", "PATH_TRAVERSAL")
    base_resolved = base.resolve()
    cursor = base_resolved
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise StorageError("symbolic links are forbidden inside managed roots", "SYMLINK_FORBIDDEN")
    resolved = cursor.resolve()
    try:
        resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise StorageError("path escapes managed root", "PATH_TRAVERSAL") from exc
    if must_exist and not resolved.exists():
        raise StorageError(f"path not found: {relative_path}", "NOT_FOUND", 404)
    return resolved


def compare_semver(left: str, right: str) -> int:
    lt = parse_semver(left)
    rt = parse_semver(right)
    return (lt > rt) - (lt < rt)


EdgeVerifier = Callable[[str, dict[str, Any]], tuple[bool, str]]


def default_http_edge_verifier(base_url: str, target_version: str, manifest: dict[str, Any]) -> tuple[bool, str]:
    if not base_url:
        return False, "CDN_PUBLIC_BASE_URL is not configured"
    archives = manifest.get("archives") or []
    if not archives:
        return False, "manifest has no archives to verify"
    for item in archives:
        rel = item["relativePath"]
        expected_bytes = int(item["bytes"])
        expected_sha = item["sha256"]
        url = base_url.rstrip("/") + "/" + urllib.parse.quote(rel, safe="/")
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "wf-dlc-node/1.0"})
        h = hashlib.sha256()
        total = 0
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status != 200:
                    return False, f"edge returned HTTP {resp.status} for {rel}"
                while chunk := resp.read(256 * 1024):
                    h.update(chunk)
                    total += len(chunk)
        except Exception as exc:
            return False, f"edge verification failed for {rel}: {exc}"
        if total != expected_bytes or h.hexdigest() != expected_sha:
            return False, f"edge bytes/sha256 mismatch for {rel}"
    return True, f"verified {len(archives)} archive(s) on {base_url}"


class NodeStorage:
    """Thread-safe manager for cn/, store/, patches/, overlay/, releases/, and clients/."""

    def __init__(
        self,
        config: NodeConfig,
        *,
        edge_verifier: EdgeVerifier | None = None,
    ) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._client_hash_cache: dict[str, tuple[int, int, str]] = {}
        self._edge_verifier = edge_verifier

    def disk_free_bytes(self) -> int | None:
        target = self.config.data_root
        while not target.exists() and target != target.parent:
            target = target.parent
        try:
            return shutil.disk_usage(target).free
        except OSError:
            return None

    def baseline_ready(self) -> bool:
        cn = self.config.cn_dir
        return cn.is_dir() and not cn.is_symlink() and (cn / "entities").is_dir()

    def store_ready(self) -> bool:
        store = self.config.store_dir
        if not store.is_dir() or store.is_symlink():
            return False
        try:
            next(store.iterdir())
            return True
        except StopIteration:
            return False

    def clients_ready(self) -> bool:
        clients = self.config.clients_dir
        return clients.is_dir() and not clients.is_symlink()

    def _read_patch_manifest(self, version_dir: Path) -> dict[str, Any] | None:
        manifest_path = version_dir / "patch-manifest.json"
        if not manifest_path.exists():
            return None
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise StorageError(f"invalid patch-manifest.json in {version_dir.name}", "INVALID_MANIFEST")
        try:
            raw = manifest_path.read_bytes()
            doc = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise StorageError(f"corrupt patch-manifest.json in {version_dir.name}", "INVALID_MANIFEST") from exc
        if not isinstance(doc, dict) or doc.get("schema") != 1:
            raise StorageError(f"unsupported manifest schema in {version_dir.name}", "INVALID_MANIFEST")
        if doc.get("targetVersion") != version_dir.name:
            raise StorageError(
                f"manifest targetVersion mismatch in {version_dir.name}",
                "INVALID_MANIFEST",
            )
        parse_semver(doc["targetVersion"], "targetVersion")
        doc["_manifestSha256"] = sha256_bytes(raw)
        return doc

    def list_patches(self) -> list[dict[str, Any]]:
        patches_dir = self.config.patches_dir
        if not patches_dir.is_dir() or patches_dir.is_symlink():
            return []
        entries: list[dict[str, Any]] = []
        for child in patches_dir.iterdir():
            if child.name.startswith(".") or not child.is_dir() or child.is_symlink():
                continue
            try:
                parse_semver(child.name)
            except ValueError:
                continue
            doc = self._read_patch_manifest(child)
            if doc is None:
                continue
            entries.append({
                "baseVersion": doc.get("baseVersion"),
                "targetVersion": doc["targetVersion"],
                "compatibleClient": str(doc.get("compatibleClient", COMPATIBLE_CLIENT_DEFAULT)),
                "archiveCount": len(doc.get("archives") or []),
                "manifestSha256": doc["_manifestSha256"],
                "hasReleaseBundle": self._release_bundle_path(doc["targetVersion"]).is_file(),
            })
        entries.sort(key=lambda item: parse_semver(item["targetVersion"]))
        return entries

    def latest_disk_version(self) -> str:
        patches = self.list_patches()
        if not patches:
            return self.config.base_version
        return patches[-1]["targetVersion"]

    def list_release_versions(self) -> list[str]:
        releases_dir = self.config.releases_dir
        if not releases_dir.is_dir() or releases_dir.is_symlink():
            return []
        versions: list[str] = []
        for child in releases_dir.iterdir():
            if not child.is_dir() or child.is_symlink():
                continue
            try:
                parse_semver(child.name)
            except ValueError:
                continue
            if (child / "bundle.json").is_file() and not (child / "bundle.json").is_symlink():
                versions.append(child.name)
        versions.sort(key=parse_semver)
        return versions

    def list_clients(self) -> dict[str, Any]:
        clients_dir = self.config.clients_dir
        prefix = self.config.clients_download_prefix
        if not clients_dir.is_dir() or clients_dir.is_symlink():
            return {"downloadPrefix": prefix, "clients": []}

        meta_map: dict[str, dict[str, Any]] = {}
        meta_path = clients_dir / "clients-manifest.json"
        if meta_path.is_file() and not meta_path.is_symlink():
            try:
                parsed = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    items = parsed.get("clients", parsed)
                    if isinstance(items, dict):
                        meta_map = {k: v for k, v in items.items() if isinstance(v, dict)}
                    elif isinstance(items, list):
                        for item in items:
                            if isinstance(item, dict) and isinstance(item.get("filename"), str):
                                meta_map[item["filename"]] = item
            except Exception:
                meta_map = {}

        results: list[dict[str, Any]] = []
        for child in sorted(clients_dir.iterdir(), key=lambda p: p.name.lower()):
            if child.name.startswith(".") or child.is_symlink() or not child.is_file():
                continue
            suffix = child.suffix.lower()
            if suffix not in {".apk", ".ipa"}:
                continue
            platform = "android" if suffix == ".apk" else "ios"
            stat = child.stat()
            if stat.st_size <= 0:
                continue
            cached = self._client_hash_cache.get(child.name)
            if cached and cached[0] == stat.st_size and cached[1] == stat.st_mtime_ns:
                digest = cached[2]
            else:
                digest = _sha256_file(child)
                self._client_hash_cache[child.name] = (stat.st_size, stat.st_mtime_ns, digest)
            meta = meta_map.get(child.name, {})
            results.append({
                "filename": child.name,
                "platform": platform,
                "bytes": stat.st_size,
                "sha256": digest,
                "downloadPath": f"{prefix.rstrip('/')}/{urllib.parse.quote(child.name)}",
                "version": str(meta["version"]) if meta.get("version") is not None else None,
                "label": str(meta["label"]) if meta.get("label") is not None else None,
                "notes": str(meta["notes"]) if meta.get("notes") is not None else None,
            })
        return {"downloadPrefix": prefix, "clients": results}

    def _release_bundle_path(self, version: str) -> Path:
        parse_semver(version, "version")
        return self.config.releases_dir / version / "bundle.json"

    def get_patch_manifest(self, version: str) -> dict[str, Any]:
        parse_semver(version, "version")
        version_dir = safe_resolve_child(self.config.patches_dir, version, must_exist=True)
        doc = self._read_patch_manifest(version_dir)
        if doc is None:
            raise StorageError(f"patch manifest missing for {version}", "NOT_FOUND", 404)
        manifest_sha = doc.pop("_manifestSha256")
        bundle_path = self._release_bundle_path(version)
        bundle_sha = _sha256_file(bundle_path) if bundle_path.is_file() else None
        bundle_bytes = bundle_path.stat().st_size if bundle_path.is_file() else None
        return {
            "targetVersion": version,
            "manifestSha256": manifest_sha,
            "manifest": doc,
            "hasReleaseBundle": bundle_path.is_file(),
            "bundleSha256": bundle_sha,
            "bundleBytes": bundle_bytes,
        }

    def get_release_bundle(self, version: str, have_digests: set[str] | None = None) -> dict[str, Any]:
        parse_semver(version, "version")
        bundle_path = self._release_bundle_path(version)
        if not bundle_path.is_file() or bundle_path.is_symlink():
            raise StorageError(f"release bundle not found for {version}", "NOT_FOUND", 404)
        doc = json.loads(bundle_path.read_text(encoding="utf-8"))
        manifest = doc.get("manifest")
        objects = doc.get("objects")
        if not isinstance(manifest, dict) or not isinstance(objects, dict):
            raise StorageError("invalid release bundle format", "INVALID_BUNDLE", 500)
        recomputed = compute_release_digest(manifest)
        if manifest.get("releaseDigest") != recomputed:
            raise StorageError("release bundle digest mismatch", "DIGEST_MISMATCH", 500)

        have = {d for d in (have_digests or set()) if PREFIXED_SHA256_RE.match(d)}
        filtered_objects: dict[str, Any] = {}
        omitted: list[str] = []
        for digest, value in objects.items():
            if not PREFIXED_SHA256_RE.match(digest):
                raise StorageError("release bundle contains invalid object digest", "INVALID_BUNDLE", 500)
            if digest in have:
                omitted.append(digest)
                continue
            if sha256_object(value) != digest:
                raise StorageError(f"object digest mismatch: {digest}", "DIGEST_MISMATCH", 500)
            filtered_objects[digest] = value

        return {
            "contractVersion": CONTRACT_VERSION,
            "targetVersion": version,
            "manifest": manifest,
            "objects": filtered_objects,
            "omittedObjects": sorted(omitted),
        }

    def _validate_archive_list(self, archives_spec: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(archives_spec, list) or not archives_spec:
            raise StorageError("archives must be a non-empty list", "INVALID_ARCHIVE")
        seen_paths: set[str] = set()
        validated: list[dict[str, Any]] = []
        for entry in archives_spec:
            if not isinstance(entry, dict):
                raise StorageError("archive entry must be an object", "INVALID_ARCHIVE")
            rel = entry.get("relativePath")
            layer = entry.get("layer")
            order = entry.get("order")
            content_b64 = entry.get("contentBase64")
            if layer not in ALLOWED_LAYERS:
                raise StorageError(f"invalid archive layer: {layer}", "INVALID_ARCHIVE")
            if not isinstance(order, int) or order < 1:
                raise StorageError("archive order must be integer >= 1", "INVALID_ARCHIVE")
            if not isinstance(rel, str) or not rel.startswith(f"archive-{layer}-diff/") or not rel.endswith(".zip"):
                raise StorageError(f"invalid relativePath for layer {layer}: {rel}", "INVALID_ARCHIVE")
            parts = rel.split("/")
            if "\\" in rel or "\x00" in rel or len(parts) != 2 or any(p in {"", ".", ".."} for p in parts):
                raise StorageError(f"archive relativePath contains forbidden segment: {rel}", "INVALID_ARCHIVE")
            if rel in seen_paths:
                raise StorageError(f"duplicate archive relativePath: {rel}", "INVALID_ARCHIVE")
            seen_paths.add(rel)
            if not isinstance(content_b64, str):
                raise StorageError("archive contentBase64 must be a string", "INVALID_ARCHIVE")
            try:
                raw = base64.b64decode(content_b64.encode("ascii"), validate=True)
            except Exception as exc:
                raise StorageError(f"invalid base64 payload for {rel}", "INVALID_ARCHIVE") from exc
            if len(raw) == 0 or len(raw) > 5 * 1024 * 1024:
                raise StorageError(f"archive size out of bounds (1..5MiB): {rel}", "INVALID_ARCHIVE")
            expected_sha = entry.get("sha256")
            actual_sha = sha256_bytes(raw)
            if expected_sha is not None and expected_sha != actual_sha:
                raise StorageError(f"archive sha256 mismatch for {rel}", "DIGEST_MISMATCH")
            validated.append({
                "relativePath": rel,
                "layer": layer,
                "order": order,
                "bytes": len(raw),
                "sha256": actual_sha,
                "_raw": raw,
            })
        return validated

    def _promote_to_overlay(self, version_dir: Path, manifest: dict[str, Any]) -> None:
        overlay_dir = self.config.overlay_dir
        overlay_dir.mkdir(parents=True, exist_ok=True)
        for item in manifest.get("archives") or []:
            rel = item["relativePath"]
            src = safe_resolve_child(version_dir, rel, must_exist=True)
            dst = safe_resolve_child(overlay_dir, rel, must_exist=False)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(dst.suffix + ".tmp")
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)

    def _write_release_bundle(self, version: str, release_bundle: dict[str, Any]) -> tuple[str, int]:
        manifest = release_bundle.get("manifest")
        objects = release_bundle.get("objects")
        if not isinstance(manifest, dict) or not isinstance(objects, dict):
            raise StorageError("releaseBundle must include manifest and objects", "INVALID_BUNDLE")
        if manifest.get("assetVersion") != version:
            raise StorageError("releaseBundle manifest.assetVersion must match targetVersion", "INVALID_BUNDLE")
        expected_digest = compute_release_digest(manifest)
        if manifest.get("releaseDigest") != expected_digest:
            raise StorageError("releaseBundle manifest.releaseDigest mismatch", "DIGEST_MISMATCH")
        for digest, value in objects.items():
            if not PREFIXED_SHA256_RE.match(digest) or sha256_object(value) != digest:
                raise StorageError(f"releaseBundle object digest mismatch: {digest}", "DIGEST_MISMATCH")

        target_dir = self.config.releases_dir / version
        target_dir.mkdir(parents=True, exist_ok=True)
        raw = canonical_json_bytes({"manifest": manifest, "objects": objects})
        bundle_path = target_dir / "bundle.json"
        tmp = target_dir / ".bundle.json.tmp"
        tmp.write_bytes(raw)
        os.replace(tmp, bundle_path)
        return sha256_bytes(raw), len(raw)

    def publish_compiled_bundle(
        self,
        version: str,
        release_bundle: dict[str, Any],
        *,
        patch_manifest_sha256: str,
    ) -> dict[str, Any]:
        parse_semver(version, "version")
        manifest = release_bundle.get("manifest") if isinstance(release_bundle, dict) else None
        objects = release_bundle.get("objects") if isinstance(release_bundle, dict) else None
        if not isinstance(manifest, dict) or not isinstance(objects, dict):
            raise StorageError("releaseBundle must include manifest and objects", "INVALID_BUNDLE")
        if manifest.get("assetVersion") != version:
            raise StorageError("releaseBundle manifest.assetVersion must match targetVersion", "INVALID_BUNDLE")
        expected_digest = compute_release_digest(manifest)
        if manifest.get("releaseDigest") != expected_digest:
            raise StorageError("releaseBundle manifest.releaseDigest mismatch", "DIGEST_MISMATCH")
        for digest, value in objects.items():
            if not PREFIXED_SHA256_RE.match(digest) or sha256_object(value) != digest:
                raise StorageError(f"releaseBundle object digest mismatch: {digest}", "DIGEST_MISMATCH")

        with self._lock:
            latest = self.latest_disk_version()
            if compare_semver(version, latest) < 0:
                raise StorageError(
                    f"targetVersion {version} is lower than latest built patch {latest}",
                    "VERSION_NOT_MONOTONIC",
                    409,
                )
            if version != latest:
                raise StorageError(
                    f"patch {version} must be built before compiling (latest built is {latest})",
                    "PATCH_NOT_BUILT",
                    409,
                )
            patch_info = self.get_patch_manifest(version)
            if patch_info["manifestSha256"] != patch_manifest_sha256:
                raise StorageError("patch manifest changed during compile", "MANIFEST_CHANGED", 409)
            patch_manifest = patch_info["manifest"]
            if str(patch_manifest.get("compatibleClient", COMPATIBLE_CLIENT_DEFAULT)) != COMPATIBLE_CLIENT_DEFAULT:
                raise StorageError(
                    f"compatibleClient must be '{COMPATIBLE_CLIENT_DEFAULT}' for unmodified CN clients",
                    "UNSUPPORTED_CLIENT",
                    400,
                )
            bundle_path = self._release_bundle_path(version)
            if patch_info["hasReleaseBundle"] or bundle_path.exists() or bundle_path.is_symlink():
                raise StorageError(
                    f"release bundle already exists for {version}; versions are immutable",
                    "RELEASE_BUNDLE_EXISTS",
                    409,
                )
            bundle_sha, bundle_bytes = self._write_release_bundle(version, release_bundle)
            edge_ok, edge_note = self._verify_edge(version, patch_manifest)
            if not edge_ok:
                try:
                    if bundle_path.is_file() and not bundle_path.is_symlink():
                        bundle_path.unlink()
                    bundle_path.parent.rmdir()
                except OSError:
                    pass
                raise StorageError(f"edge verification failed: {edge_note}", "EDGE_VERIFICATION_FAILED", 502)
            return {
                "targetVersion": version,
                "fromVersion": str(patch_manifest.get("baseVersion") or self.config.base_version),
                "compatibleClient": COMPATIBLE_CLIENT_DEFAULT,
                "manifestSha256": patch_info["manifestSha256"],
                "releaseDigest": expected_digest,
                "bundleSha256": bundle_sha,
                "bundleBytes": bundle_bytes,
                "objectCount": len(objects),
                "edgeVerified": edge_ok,
                "edgeNote": edge_note,
                "hasReleaseBundle": True,
            }

    def _verify_edge(self, target_version: str, manifest: dict[str, Any]) -> tuple[bool, str | None]:
        if self._edge_verifier is not None:
            ok, note = self._edge_verifier(target_version, manifest)
            return ok, note
        if self.config.verify_edge_on_publish:
            ok, note = default_http_edge_verifier(
                self.config.cdn_public_base_url,
                target_version,
                manifest,
            )
            return ok, note
        return True, "edge verification skipped (DLC_NODE_VERIFY_EDGE=0)"

    def _assert_forward_only(self, target_version: str) -> str:
        latest = self.latest_disk_version()
        if compare_semver(target_version, latest) <= 0:
            raise StorageError(
                f"targetVersion {target_version} must be strictly greater than current latest {latest}",
                "VERSION_NOT_MONOTONIC",
                409,
            )
        target_dir = self.config.patches_dir / target_version
        if target_dir.exists():
            raise StorageError(
                f"patch directory already exists for {target_version}; reusing versions is forbidden",
                "VERSION_EXISTS",
                409,
            )
        return latest

    def build_release(self, payload: dict[str, Any]) -> dict[str, Any]:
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
        archives = self._validate_archive_list(payload.get("archives") or [])
        release_bundle = payload.get("releaseBundle")

        with self._lock:
            from_version = self._assert_forward_only(target_version)
            self.config.patches_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=f".staging-{target_version}-", dir=self.config.patches_dir) as tmpdir:
                stage = Path(tmpdir) / target_version
                stage.mkdir(parents=True, exist_ok=True)
                manifest_archives = []
                for item in archives:
                    dest = safe_resolve_child(stage, item["relativePath"], must_exist=False)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(item["_raw"])
                    manifest_archives.append({
                        "relativePath": item["relativePath"],
                        "layer": item["layer"],
                        "order": item["order"],
                        "bytes": item["bytes"],
                        "sha256": item["sha256"],
                    })
                manifest: dict[str, Any] = {
                    "schema": 1,
                    "baseVersion": from_version,
                    "targetVersion": target_version,
                    "compatibleClient": compatible_client,
                    "archives": manifest_archives,
                }
                manifest_bytes = canonical_json_bytes(manifest)
                # Publish patch-manifest.json last inside staging before atomic move.
                (stage / "patch-manifest.json").write_bytes(manifest_bytes)
                final_dir = self.config.patches_dir / target_version
                os.rename(stage, final_dir)

            self._promote_to_overlay(final_dir, manifest)
            bundle_sha: str | None = None
            bundle_bytes: int | None = None
            if release_bundle is not None:
                bundle_sha, bundle_bytes = self._write_release_bundle(target_version, release_bundle)
            edge_ok, edge_note = self._verify_edge(target_version, manifest)

            return {
                "targetVersion": target_version,
                "fromVersion": from_version,
                "compatibleClient": compatible_client,
                "manifestSha256": sha256_bytes(manifest_bytes),
                "bundleSha256": bundle_sha,
                "bundleBytes": bundle_bytes,
                "edgeVerified": edge_ok,
                "edgeNote": edge_note,
                "hasReleaseBundle": bundle_sha is not None,
            }

    def rollback_forward(self, payload: dict[str, Any]) -> dict[str, Any]:
        source_version = str(payload.get("sourceVersion", ""))
        target_version = str(payload.get("targetVersion", ""))
        parse_semver(source_version, "sourceVersion")
        parse_semver(target_version, "targetVersion")
        note = str(payload.get("note", "")).strip()[:200]

        with self._lock:
            from_version = self._assert_forward_only(target_version)
            source_dir = safe_resolve_child(self.config.patches_dir, source_version, must_exist=True)
            source_doc = self._read_patch_manifest(source_dir)
            if source_doc is None:
                raise StorageError(f"source patch manifest missing for {source_version}", "NOT_FOUND", 404)
            source_archives = source_doc.get("archives") or []
            if not source_archives:
                raise StorageError(f"source patch {source_version} has no archives", "INVALID_MANIFEST")

            with tempfile.TemporaryDirectory(prefix=f".staging-{target_version}-", dir=self.config.patches_dir) as tmpdir:
                stage = Path(tmpdir) / target_version
                stage.mkdir(parents=True, exist_ok=True)
                copied_archives = []
                for item in source_archives:
                    rel = item["relativePath"]
                    src = safe_resolve_child(source_dir, rel, must_exist=True)
                    dst = safe_resolve_child(stage, rel, must_exist=False)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    copied_archives.append({
                        "relativePath": rel,
                        "layer": item["layer"],
                        "order": item["order"],
                        "bytes": src.stat().st_size,
                        "sha256": _sha256_file(src),
                    })
                manifest: dict[str, Any] = {
                    "schema": 1,
                    "baseVersion": from_version,
                    "targetVersion": target_version,
                    "compatibleClient": str(source_doc.get("compatibleClient", COMPATIBLE_CLIENT_DEFAULT)),
                    "rollbackFrom": source_version,
                    "archives": copied_archives,
                }
                if note:
                    manifest["note"] = note
                manifest_bytes = canonical_json_bytes(manifest)
                (stage / "patch-manifest.json").write_bytes(manifest_bytes)
                final_dir = self.config.patches_dir / target_version
                os.rename(stage, final_dir)

            self._promote_to_overlay(final_dir, manifest)

            bundle_sha: str | None = None
            bundle_bytes: int | None = None
            source_bundle_path = self._release_bundle_path(source_version)
            if source_bundle_path.is_file() and not source_bundle_path.is_symlink():
                src_bundle = json.loads(source_bundle_path.read_text(encoding="utf-8"))
                new_manifest = dict(src_bundle["manifest"])
                new_manifest["assetVersion"] = target_version
                new_manifest["releaseDigest"] = compute_release_digest(new_manifest)
                bundle_sha, bundle_bytes = self._write_release_bundle(
                    target_version,
                    {"manifest": new_manifest, "objects": src_bundle["objects"]},
                )

            edge_ok, edge_note = self._verify_edge(target_version, manifest)
            return {
                "targetVersion": target_version,
                "fromVersion": from_version,
                "compatibleClient": manifest["compatibleClient"],
                "manifestSha256": sha256_bytes(manifest_bytes),
                "bundleSha256": bundle_sha,
                "bundleBytes": bundle_bytes,
                "edgeVerified": edge_ok,
                "edgeNote": edge_note,
                "hasReleaseBundle": bundle_sha is not None,
            }
