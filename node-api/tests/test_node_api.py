"""Unit tests for node-api authentication, safety locks, clients, overlay, and releases."""
from __future__ import annotations

import base64
import hashlib
import importlib
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

canonical_json = importlib.import_module("node-api.canonical_json")
config_mod = importlib.import_module("node-api.config")
server_mod = importlib.import_module("node-api.server")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class NodeApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "cn" / "entities").mkdir(parents=True)
        (self.root / "store").mkdir()
        (self.root / "store" / "marker").write_text("ok", encoding="utf-8")
        (self.root / "patches").mkdir()
        (self.root / "releases").mkdir()
        (self.root / "clients").mkdir()
        (self.root / "clients" / "WF-Test-Android.apk").write_bytes(b"fake-apk-payload")
        (self.root / "clients" / "WF-Test-iOS.ipa").write_bytes(b"fake-ipa-payload")
        (self.root / "clients" / "clients-manifest.json").write_text(
            json.dumps({
                "clients": {
                    "WF-Test-Android.apk": {"version": "1.8.1", "label": "Android CN"},
                    "WF-Test-iOS.ipa": {"version": "1.8.4", "label": "iOS CN"},
                }
            }),
            encoding="utf-8",
        )
        self.token = "test-token-0123456789abcdef"
        self.edge_calls: list[str] = []
        self.config = config_mod.NodeConfig(
            data_root=self.root,
            listen_host="127.0.0.1",
            listen_port=0,
            token=self.token,
            clients_download_prefix="/downloads",
        )
        self.httpd = server_mod.create_server(
            self.config,
            edge_verifier=lambda ver, _manifest: (self.edge_calls.append(ver) or True, "verified"),
        )
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _req(self, method: str, path: str, *, body=None, token: str | None = None):
        url = f"http://127.0.0.1:{self.port}{path}"
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_config_rejects_missing_token_and_non_official_profile(self) -> None:
        with self.assertRaises(config_mod.NodeConfigError):
            config_mod.NodeConfig(data_root=self.root, listen_host="127.0.0.1", listen_port=8790, token="")
        with self.assertRaises(config_mod.NodeConfigError):
            config_mod.NodeConfig(data_root=self.root, listen_host="127.0.0.1", listen_port=8790, token="short")
        with self.assertRaises(config_mod.NodeConfigError):
            config_mod.NodeConfig(
                data_root=self.root,
                listen_host="127.0.0.1",
                listen_port=8790,
                token=self.token,
                client_profile="test-v35e",
            )

    def test_auth_required_and_health_handshake(self) -> None:
        code, payload = self._req("GET", "/internal/v1/health")
        self.assertEqual(code, 401)
        self.assertEqual(payload["code"], "UNAUTHORIZED")

        code, payload = self._req("GET", "/internal/v1/health", token="wrong-token-value-12345")
        self.assertEqual(code, 401)

        code, payload = self._req("GET", "/internal/v1/health", token=self.token)
        self.assertEqual(code, 200)
        self.assertEqual(payload["contractVersion"], "dlc-node-v1")
        self.assertEqual(payload["baseVersion"], "1.4.54")
        self.assertEqual(payload["clientProfile"], "official")
        self.assertTrue(payload["baselineReady"])
        self.assertTrue(payload["storeReady"])
        self.assertTrue(payload["clientsReady"])

    def test_clients_listing_apk_and_ipa_only(self) -> None:
        (self.root / "clients" / "notes.txt").write_text("ignore", encoding="utf-8")
        link = self.root / "clients" / "evil.apk"
        link.symlink_to(self.root / "store" / "marker")

        code, payload = self._req("GET", "/internal/v1/clients", token=self.token)
        self.assertEqual(code, 200)
        self.assertEqual(payload["downloadPrefix"], "/downloads")
        names = [item["filename"] for item in payload["clients"]]
        self.assertEqual(names, ["WF-Test-Android.apk", "WF-Test-iOS.ipa"])
        android = payload["clients"][0]
        self.assertEqual(android["platform"], "android")
        self.assertEqual(android["version"], "1.8.1")
        self.assertEqual(android["downloadPath"], "/downloads/WF-Test-Android.apk")
        self.assertEqual(android["sha256"], _sha256(b"fake-apk-payload"))

    def test_build_bundle_and_forward_only_rollback(self) -> None:
        raw_zip = b"PK\x03\x04dummy-patch-1.4.55"
        obj_table = {"hp": 100, "name": "test"}
        obj_digest = canonical_json.sha256_object(obj_table)
        cat_obj = {"targetVersion": "1.4.55"}
        cat_digest = canonical_json.sha256_object(cat_obj)
        sum_obj = {"assetVersion": "1.4.55"}
        sum_digest = canonical_json.sha256_object(sum_obj)
        manifest_no_digest = {
            "schemaVersion": 1,
            "assetVersion": "1.4.55",
            "runtimeSchemaVersion": 1,
            "generatorVersion": 3,
            "gameCalendarUtcOffsetMinutes": 480,
            "tables": {
                "unit.json": {
                    "object": obj_digest,
                    "scope": "cdn",
                    "converterId": "unit",
                    "converterVersion": 1,
                    "sources": ["character/character.orderedmap"],
                }
            },
            "catalog": {"object": cat_digest},
            "summary": {"object": sum_digest},
        }
        manifest = {
            **manifest_no_digest,
            "releaseDigest": canonical_json.compute_release_digest(manifest_no_digest),
        }

        code, built = self._req(
            "POST",
            "/internal/v1/releases/build",
            token=self.token,
            body={
                "targetVersion": "1.4.55",
                "clientProfile": "official",
                "archives": [
                    {
                        "relativePath": "archive-common-diff/common-1.4.54-1.4.55.zip",
                        "layer": "common",
                        "order": 1,
                        "contentBase64": _b64(raw_zip),
                        "sha256": _sha256(raw_zip),
                    }
                ],
                "releaseBundle": {
                    "manifest": manifest,
                    "objects": {
                        obj_digest: obj_table,
                        cat_digest: cat_obj,
                        sum_digest: sum_obj,
                    },
                },
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(built["edgeVerified"])
        self.assertEqual(self.edge_calls, ["1.4.55"])
        overlay_file = self.root / "overlay" / "archive-common-diff" / "common-1.4.54-1.4.55.zip"
        self.assertEqual(overlay_file.read_bytes(), raw_zip)

        # Delta bundle omits already-present objects
        code, bundle = self._req(
            "GET",
            f"/internal/v1/releases/1.4.55/bundle?have={obj_digest}",
            token=self.token,
        )
        self.assertEqual(code, 200)
        self.assertNotIn(obj_digest, bundle["objects"])
        self.assertIn(cat_digest, bundle["objects"])
        self.assertEqual(bundle["omittedObjects"], [obj_digest])

        # Reusing or downgrading version must fail
        code, err = self._req(
            "POST",
            "/internal/v1/releases/build",
            token=self.token,
            body={
                "targetVersion": "1.4.55",
                "archives": [
                    {
                        "relativePath": "archive-common-diff/common-1.4.54-1.4.55.zip",
                        "layer": "common",
                        "order": 1,
                        "contentBase64": _b64(raw_zip),
                    }
                ],
            },
        )
        self.assertEqual(code, 409)
        self.assertEqual(err["code"], "VERSION_NOT_MONOTONIC")

        # Forward-only rollback produces 1.4.56 with recomputed releaseDigest
        code, rolled = self._req(
            "POST",
            "/internal/v1/releases/rollback",
            token=self.token,
            body={"sourceVersion": "1.4.55", "targetVersion": "1.4.56", "note": "rollback test"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(rolled["targetVersion"], "1.4.56")
        self.assertEqual(rolled["fromVersion"], "1.4.55")
        self.assertTrue(rolled["hasReleaseBundle"])
        code, rb_bundle = self._req("GET", "/internal/v1/releases/1.4.56/bundle", token=self.token)
        self.assertEqual(code, 200)
        self.assertEqual(rb_bundle["manifest"]["assetVersion"], "1.4.56")

    def test_rejects_path_traversal_and_non_official_validate(self) -> None:
        code, err = self._req(
            "POST",
            "/internal/v1/releases/build",
            token=self.token,
            body={
                "targetVersion": "1.4.55",
                "archives": [
                    {
                        "relativePath": "archive-common-diff/../evil.zip",
                        "layer": "common",
                        "order": 1,
                        "contentBase64": _b64(b"abc"),
                    }
                ],
            },
        )
        self.assertEqual(code, 400)
        self.assertEqual(err["code"], "INVALID_ARCHIVE")

        code, err = self._req(
            "POST",
            "/internal/v1/validate",
            token=self.token,
            body={"clientProfile": "test-v34"},
        )
        self.assertEqual(code, 400)
        self.assertEqual(err["code"], "CLIENT_PROFILE_LOCKED")

    def _fake_checkout(self) -> Path:
        checkout = self.root / "fake-startpoint-cn"
        (checkout / "src" / "content" / "sync").mkdir(parents=True)
        (checkout / "node_modules" / "ts-node").mkdir(parents=True)
        (checkout / "package.json").write_text("{}", encoding="utf-8")
        (checkout / "tsconfig.json").write_text("{}", encoding="utf-8")
        (checkout / "src" / "content" / "sync" / "engine.ts").write_text("", encoding="utf-8")
        (checkout / "node_modules" / "ts-node" / "package.json").write_text("{}", encoding="utf-8")
        return checkout

    def _write_fake_sync_output(self, store_dir: Path, state_dir: Path, version: str, *, corrupt: bool = False):
        table_obj = {"hp": 100, "name": "test"}
        cat_obj = {"targetVersion": version}
        sum_obj = {"assetVersion": version}
        digests = {
            "table": canonical_json.sha256_object(table_obj),
            "catalog": canonical_json.sha256_object(cat_obj),
            "summary": canonical_json.sha256_object(sum_obj),
        }
        objects_dir = store_dir / "objects"
        objects_dir.mkdir(parents=True, exist_ok=True)
        for name, value in (("table", table_obj), ("catalog", cat_obj), ("summary", sum_obj)):
            digest = digests[name]
            raw = canonical_json.canonical_json_bytes(value)
            if corrupt and name == "table":
                raw = canonical_json.canonical_json_bytes({"hp": 999, "name": "tampered"})
            (objects_dir / f"{digest.split(':', 1)[1]}.json").write_bytes(raw)
        manifest_no_digest = {
            "schemaVersion": 1,
            "assetVersion": version,
            "runtimeSchemaVersion": 1,
            "generatorVersion": 3,
            "gameCalendarUtcOffsetMinutes": 480,
            "tables": {
                "unit.json": {
                    "object": digests["table"],
                    "scope": "cdn",
                    "converterId": "unit",
                    "converterVersion": 1,
                    "sources": ["character/character.orderedmap"],
                }
            },
            "catalog": {"object": digests["catalog"]},
            "summary": {"object": digests["summary"]},
        }
        manifest = {
            **manifest_no_digest,
            "releaseDigest": canonical_json.compute_release_digest(manifest_no_digest),
        }
        hexdigest = manifest["releaseDigest"].split(":", 1)[1]
        release_rel = f"releases/{version}-{hexdigest}/manifest.json"
        manifest_path = store_dir / release_rel
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_bytes(canonical_json.canonical_json_bytes(manifest))
        pointer = {"schemaVersion": 1, "assetVersion": version, "release": release_rel}
        (state_dir / "current.json").write_bytes(canonical_json.canonical_json_bytes(pointer))
        return manifest, digests

    def _build_patch(self, version: str) -> None:
        raw_zip = f"PK\x03\x04dummy-patch-{version}".encode("latin-1")
        code, payload = self._req(
            "POST",
            "/internal/v1/releases/build",
            token=self.token,
            body={
                "targetVersion": version,
                "clientProfile": "official",
                "archives": [
                    {
                        "relativePath": f"archive-common-diff/common-1.4.54-{version}.zip",
                        "layer": "common",
                        "order": 1,
                        "contentBase64": _b64(raw_zip),
                        "sha256": _sha256(raw_zip),
                    }
                ],
            },
        )
        self.assertEqual(code, 200, payload)
        self.assertFalse(payload["hasReleaseBundle"])

    def test_validate_reports_content_sync_and_wfx_advisory(self) -> None:
        code, payload = self._req(
            "POST",
            "/internal/v1/validate",
            token=self.token,
            body={"clientProfile": "official"},
        )
        self.assertEqual(code, 200)
        checks = {item["name"]: item for item in payload["checks"]}
        self.assertIn("content-sync", checks)
        self.assertFalse(checks["content-sync"]["ok"])
        self.assertIn("wfx-gate", checks)
        self.assertTrue(payload["advisories"])
        self.assertEqual(payload["advisories"][0]["name"], "official-provides-evidence")
        self.assertFalse(payload["advisories"][0]["ok"])
        self.assertFalse(payload["ok"])

    def test_compile_release_http_with_fake_sync_runner(self) -> None:
        release_compiler = importlib.import_module("node-api.release_compiler")
        checkout = self._fake_checkout()
        config = config_mod.NodeConfig(
            data_root=self.root,
            listen_host="127.0.0.1",
            listen_port=0,
            token=self.token,
            clients_download_prefix="/downloads",
            content_sync_server_root=checkout,
        )
        httpd = server_mod.create_server(
            config,
            edge_verifier=lambda ver, _manifest: (self.edge_calls.append(ver) or True, "verified"),
        )
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        original_runner = release_compiler.run_content_sync_subprocess
        calls = []

        def fake_runner(*, config, store_dir, state_dir, target_version, mode, result_path):
            calls.append({"version": target_version, "mode": mode, "store": store_dir, "state": state_dir})
            manifest, _ = self._write_fake_sync_output(store_dir, state_dir, target_version)
            return {
                "status": "synchronized",
                "action": "synchronize",
                "targetVersion": target_version,
                "currentVersion": target_version,
                "reason": "test sync",
                "releaseDigest": manifest["releaseDigest"],
            }

        release_compiler.run_content_sync_subprocess = fake_runner

        def req(method: str, path: str, *, body=None):
            url = f"http://127.0.0.1:{port}{path}"
            headers = {"Authorization": f"Bearer {self.token}"}
            data = None
            if body is not None:
                data = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(request, timeout=10) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        try:
            code, health = req("GET", "/internal/v1/health")
            self.assertEqual(code, 200)
            self.assertTrue(health["contentSyncAvailable"])

            self._build_patch("1.4.55")
            code, compiled = req(
                "POST",
                "/internal/v1/releases/compile",
                body={"targetVersion": "1.4.55", "clientProfile": "official"},
            )
            self.assertEqual(code, 200, compiled)
            self.assertEqual(compiled["targetVersion"], "1.4.55")
            self.assertEqual(compiled["objectCount"], 3)
            self.assertTrue(compiled["hasReleaseBundle"])
            self.assertTrue(compiled["edgeVerified"])
            self.assertEqual(compiled["syncStatus"], "synchronized")
            self.assertEqual(calls[0]["version"], "1.4.55")
            self.assertEqual(calls[0]["mode"], "normal")
            self.assertNotEqual(calls[0]["store"], self.root)
            self.assertIn("1.4.55", self.edge_calls)

            code, bundle = req("GET", "/internal/v1/releases/1.4.55/bundle")
            self.assertEqual(code, 200)
            self.assertEqual(len(bundle["objects"]), 3)
            self.assertEqual(bundle["manifest"]["assetVersion"], "1.4.55")

            code, err = req(
                "POST",
                "/internal/v1/releases/compile",
                body={"targetVersion": "1.4.55"},
            )
            self.assertEqual(code, 409)
            self.assertEqual(err["code"], "RELEASE_BUNDLE_EXISTS")

            code, err = req(
                "POST",
                "/internal/v1/releases/compile",
                body={"targetVersion": "1.4.56"},
            )
            self.assertEqual(code, 409)
            self.assertEqual(err["code"], "PATCH_NOT_BUILT")

            self._build_patch("1.4.56")

            def corrupt_runner(*, config, store_dir, state_dir, target_version, mode, result_path):
                manifest, _ = self._write_fake_sync_output(store_dir, state_dir, target_version, corrupt=True)
                return {
                    "status": "synchronized",
                    "targetVersion": target_version,
                    "releaseDigest": manifest["releaseDigest"],
                    "reason": "tampered",
                }

            release_compiler.run_content_sync_subprocess = corrupt_runner
            code, err = req(
                "POST",
                "/internal/v1/releases/compile",
                body={"targetVersion": "1.4.56"},
            )
            self.assertEqual(code, 409)
            self.assertEqual(err["code"], "DIGEST_MISMATCH")
            self.assertFalse((self.root / "releases" / "1.4.56" / "bundle.json").exists())

            def failing_runner(*, config, store_dir, state_dir, target_version, mode, result_path):
                return {
                    "status": "blocked",
                    "targetVersion": target_version,
                    "reason": "validation failed",
                }

            release_compiler.run_content_sync_subprocess = failing_runner
            code, err = req(
                "POST",
                "/internal/v1/releases/compile",
                body={"targetVersion": "1.4.56"},
            )
            self.assertEqual(code, 500)
            self.assertEqual(err["code"], "CONTENT_SYNC_FAILED")
        finally:
            release_compiler.run_content_sync_subprocess = original_runner
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def test_compile_requires_content_sync_root(self) -> None:
        self._build_patch("1.4.55")
        code, err = self._req(
            "POST",
            "/internal/v1/releases/compile",
            token=self.token,
            body={"targetVersion": "1.4.55"},
        )
        self.assertEqual(code, 503)
        self.assertEqual(err["code"], "CONTENT_SYNC_NOT_CONFIGURED")

    def test_compile_rejects_non_official_profile(self) -> None:
        code, err = self._req(
            "POST",
            "/internal/v1/releases/compile",
            token=self.token,
            body={"targetVersion": "1.4.55", "clientProfile": "test-v34"},
        )
        self.assertEqual(code, 400)
        self.assertEqual(err["code"], "CLIENT_PROFILE_LOCKED")

    def test_sync_env_isolated_from_host_content_paths(self) -> None:
        release_compiler = importlib.import_module("node-api.release_compiler")
        import os
        saved = dict(os.environ)
        try:
            os.environ["CONTENT_DIR"] = "/should/not/leak"
            os.environ["CONTENT_RUNTIME_DIR"] = "/should/not/leak/runtime"
            os.environ["CDN_DIR"] = "/should/not/leak/cdn"
            os.environ["CONTENT_STORE_DIR"] = "/should/not/leak/store"
            os.environ["CONTENT_STATE_DIR"] = "/should/not/leak/state"
            os.environ["GAME_CALENDAR_UTC_OFFSET_MINUTES"] = "480"
            env = release_compiler._build_sync_env(
                self.config,
                Path("/tmp/isolated-store"),
                Path("/tmp/isolated-state"),
                Path("/tmp/isolated-result.json"),
                "force",
            )
        finally:
            os.environ.clear()
            os.environ.update(saved)
        self.assertEqual(env["CDN_DIR"], str(self.root))
        self.assertEqual(env["CONTENT_STORE_DIR"], "/tmp/isolated-store")
        self.assertEqual(env["CONTENT_STATE_DIR"], "/tmp/isolated-state")
        self.assertEqual(env["WF_DLC_SYNC_MODE"], "force")
        self.assertEqual(env["GAME_CALENDAR_UTC_OFFSET_MINUTES"], "480")
        self.assertNotIn("CONTENT_DIR", env)
        self.assertNotIn("CONTENT_RUNTIME_DIR", env)
        self.assertNotIn(self.token, " ".join(env.values()))


if __name__ == "__main__":
    unittest.main()
