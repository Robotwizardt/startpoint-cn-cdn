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


if __name__ == "__main__":
    unittest.main()
