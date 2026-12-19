"""Authenticated stdlib HTTP control plane for startpoint-cn-cdn."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import CONTRACT_VERSION, NodeConfig, load_config, parse_semver
from .engine_bridge import content_sync_available, engine_available, run_validation
from .release_compiler import compile_release
from .storage import EdgeVerifier, NodeStorage, StorageError

MANIFEST_ROUTE_RE = re.compile(r"^/internal/v1/releases/([0-9]+\.[0-9]+\.[0-9]+)/manifest$")
BUNDLE_ROUTE_RE = re.compile(r"^/internal/v1/releases/([0-9]+\.[0-9]+\.[0-9]+)/bundle$")


def _token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


class NodeApiApp:
    def __init__(
        self,
        config: NodeConfig,
        *,
        edge_verifier: EdgeVerifier | None = None,
    ) -> None:
        self.config = config
        self.storage = NodeStorage(config, edge_verifier=edge_verifier)
        self._expected_token_digest = _token_digest(config.token)
        self._busy_lock = threading.Lock()
        self._busy = False

    def is_authorized(self, header_value: str | None) -> bool:
        if not header_value or not header_value.startswith("Bearer "):
            return False
        presented = header_value[len("Bearer "):].strip()
        if not presented:
            return False
        return hmac.compare_digest(self._expected_token_digest, _token_digest(presented))

    def _set_busy(self, value: bool) -> bool:
        with self._busy_lock:
            if value and self._busy:
                return False
            self._busy = value
            return True

    def is_busy(self) -> bool:
        with self._busy_lock:
            return self._busy

    def handle_get(self, path: str, query: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        if path == "/internal/v1/health":
            return 200, {
                "contractVersion": CONTRACT_VERSION,
                "baseVersion": self.config.base_version,
                "clientProfile": self.config.client_profile,
                "baselineReady": self.storage.baseline_ready(),
                "storeReady": self.storage.store_ready(),
                "clientsReady": self.storage.clients_ready(),
                "latestDiskVersion": self.storage.latest_disk_version(),
                "busy": self.is_busy(),
                "diskFreeBytes": self.storage.disk_free_bytes(),
                "engineAvailable": engine_available(),
                "contentSyncAvailable": content_sync_available(self.config),
            }
        if path == "/internal/v1/state":
            patches = self.storage.list_patches()
            clients_info = self.storage.list_clients()
            return 200, {
                "contractVersion": CONTRACT_VERSION,
                "baseVersion": self.config.base_version,
                "clientProfile": self.config.client_profile,
                "baselineReady": self.storage.baseline_ready(),
                "storeReady": self.storage.store_ready(),
                "latestDiskVersion": patches[-1]["targetVersion"] if patches else self.config.base_version,
                "patches": patches,
                "releases": self.storage.list_release_versions(),
                "clientsCount": len(clients_info["clients"]),
                "busy": self.is_busy(),
                "diskFreeBytes": self.storage.disk_free_bytes(),
            }
        if path == "/internal/v1/clients":
            return 200, self.storage.list_clients()

        m = MANIFEST_ROUTE_RE.match(path)
        if m:
            return 200, self.storage.get_patch_manifest(m.group(1))

        m = BUNDLE_ROUTE_RE.match(path)
        if m:
            have: set[str] = set()
            for raw in query.get("have", []):
                for token in raw.split(","):
                    cleaned = token.strip()
                    if cleaned:
                        have.add(cleaned)
            return 200, self.storage.get_release_bundle(m.group(1), have)

        return 404, {"error": "route not found", "code": "NOT_FOUND"}

    def handle_post(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if path == "/internal/v1/validate":
            if body.get("clientProfile", "official") != "official":
                raise StorageError("only clientProfile='official' is allowed", "CLIENT_PROFILE_LOCKED", 400)
            target = body.get("targetVersion")
            if target is not None:
                parse_semver(str(target), "targetVersion")
                target = str(target)
            return 200, run_validation(self.config, self.storage, target_version=target)

        if path in {
            "/internal/v1/releases/build",
            "/internal/v1/releases/compile",
            "/internal/v1/releases/rollback",
        }:
            if not self._set_busy(True):
                return 409, {"error": "another release operation is in progress", "code": "BUSY"}
            try:
                if path.endswith("/build"):
                    return 200, self.storage.build_release(body)
                if path.endswith("/compile"):
                    return 200, compile_release(self.config, self.storage, body)
                return 200, self.storage.rollback_forward(body)
            finally:
                self._set_busy(False)

        return 404, {"error": "route not found", "code": "NOT_FOUND"}


def create_server(
    config: NodeConfig,
    *,
    edge_verifier: EdgeVerifier | None = None,
) -> ThreadingHTTPServer:
    app = NodeApiApp(config, edge_verifier=edge_verifier)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(f"[node-api] {self.address_string()} {fmt % args}\n")

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _require_auth(self) -> bool:
            if not app.is_authorized(self.headers.get("Authorization")):
                self._send_json(401, {"error": "unauthorized", "code": "UNAUTHORIZED"})
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._require_auth():
                return
            parsed = urlparse(self.path)
            try:
                status, payload = app.handle_get(parsed.path, parse_qs(parsed.query))
            except StorageError as exc:
                status, payload = exc.status, {"error": str(exc), "code": exc.code}
            except ValueError as exc:
                status, payload = 400, {"error": str(exc), "code": "BAD_REQUEST"}
            except Exception:
                status, payload = 500, {"error": "internal server error", "code": "INTERNAL_ERROR"}
            self._send_json(status, payload)

        def do_POST(self) -> None:  # noqa: N802
            if not self._require_auth():
                return
            parsed = urlparse(self.path)
            length_raw = self.headers.get("Content-Length", "0")
            if not length_raw.isdigit():
                self._send_json(400, {"error": "invalid Content-Length", "code": "BAD_REQUEST"})
                return
            length = int(length_raw)
            if length > config.max_body_bytes:
                self._send_json(413, {"error": "request body too large", "code": "PAYLOAD_TOO_LARGE"})
                return
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
            except Exception as exc:
                self._send_json(400, {"error": f"invalid JSON body: {exc}", "code": "BAD_REQUEST"})
                return
            try:
                status, payload = app.handle_post(parsed.path, body)
            except StorageError as exc:
                status, payload = exc.status, {"error": str(exc), "code": exc.code}
            except ValueError as exc:
                status, payload = 400, {"error": str(exc), "code": "BAD_REQUEST"}
            except Exception:
                status, payload = 500, {"error": "internal server error", "code": "INTERNAL_ERROR"}
            self._send_json(status, payload)

    return ThreadingHTTPServer((config.listen_host, config.listen_port), Handler)


def main() -> int:
    config = load_config()
    server = create_server(config)
    sys.stderr.write(
        f"[node-api] listening on {config.listen_host}:{config.listen_port} "
        f"(base={config.base_version}, profile={config.client_profile})\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
