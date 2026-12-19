"""Unit tests for the token-login Mod studio gateway (no real assets or secrets)."""
from __future__ import annotations

import http.client
import importlib
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

gateway_mod = importlib.import_module("node-api.studio_gateway")


class _BackendHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        return

    def _record(self, method: str, body: bytes = b"") -> None:
        self.server.records.append({  # type: ignore[attr-defined]
            "method": method,
            "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": body,
        })

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._record("GET")
        if self.path == "/api/health":
            self._send(200, b'{"ok":true}', "application/json")
        elif self.path == "/assets/app.js":
            self._send(200, b"console.log('ok');", "application/javascript")
        elif self.path in ("/", "/index.html"):
            self._send(
                200,
                b"<html><head><meta name=\"wf-studio-token\" content=\"studio-internal\"></head>"
                b"<body><div id=\"app\"></div></body></html>",
                "text/html; charset=utf-8",
            )
        else:
            self._send(404, b'{"error":"not found"}', "application/json")

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        self._record("POST", body)
        payload = json.dumps({"echo": json.loads(body.decode("utf-8"))}).encode("utf-8")
        self._send(200, payload, "application/json")


def _cookie_pair(set_cookie: str) -> str:
    return set_cookie.split(";", 1)[0]


class StudioGatewayTest(unittest.TestCase):
    ADMIN_TOKEN = "studio-admin-token-0123456789"

    def setUp(self) -> None:
        self.backend = ThreadingHTTPServer(("127.0.0.1", 0), _BackendHandler)
        self.backend.daemon_threads = True  # type: ignore[attr-defined]
        self.backend.records = []  # type: ignore[attr-defined]
        self.backend_port = self.backend.server_address[1]
        self.backend_thread = threading.Thread(target=self.backend.serve_forever, daemon=True)
        self.backend_thread.start()

        self.config = gateway_mod.StudioGatewayConfig(
            admin_token=self.ADMIN_TOKEN,
            listen_host="127.0.0.1",
            listen_port=0,
            backend_host="127.0.0.1",
            backend_port=self.backend_port,
            session_ttl_seconds=3600,
        )
        self.gateway = gateway_mod.create_server(self.config)
        self.gateway_port = self.gateway.server_address[1]
        self.gateway_thread = threading.Thread(target=self.gateway.serve_forever, daemon=True)
        self.gateway_thread.start()

    def tearDown(self) -> None:
        for server, thread in ((self.gateway, self.gateway_thread), (self.backend, self.backend_thread)):
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], list[str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.gateway_port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            body_out = response.read()
            raw_headers = response.getheaders()
            set_cookies = [v for k, v in raw_headers if k.lower() == "set-cookie"]
            headers_out = {k.lower(): v for k, v in raw_headers}
            return response.status, headers_out, set_cookies, body_out
        finally:
            conn.close()

    def _login(self) -> str:
        body = json.dumps({"token": self.ADMIN_TOKEN}).encode("utf-8")
        status, _headers, set_cookies, _body = self._request(
            "POST",
            "/_studio-auth/login",
            headers={"Content-Type": "application/json"},
            body=body,
        )
        self.assertEqual(status, 204)
        self.assertEqual(len(set_cookies), 1)
        self.assertIn("HttpOnly", set_cookies[0])
        self.assertIn("SameSite=Strict", set_cookies[0])
        return _cookie_pair(set_cookies[0])

    def test_config_fails_closed_on_short_token(self) -> None:
        with self.assertRaises(gateway_mod.StudioGatewayConfigError):
            gateway_mod.StudioGatewayConfig(admin_token="short")

    def test_unauthenticated_gets_login_page_or_401(self) -> None:
        status, headers, _cookies, body = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertIn(b"adminApiToken", body)
        self.assertIn(b"ADMIN_API_TOKEN", body)
        self.assertNotIn(self.ADMIN_TOKEN.encode("utf-8"), body)

        status, headers, _cookies, body = self._request("GET", "/api/health")
        self.assertEqual(status, 401)
        self.assertIn("application/json", headers["content-type"])
        self.assertEqual(json.loads(body), {"error": "unauthorized"})

        records_before = len(self.backend.records)  # type: ignore[attr-defined]
        self._request("GET", "/index.html")
        self._request("GET", "/api/health")
        self.assertEqual(len(self.backend.records), records_before)  # type: ignore[attr-defined]

    def test_login_cookie_and_proxy_rewrites_host_and_injects_fetch_bridge(self) -> None:
        wrong_body = json.dumps({"token": "wrong-token-0123456789"}).encode("utf-8")
        status, _headers, set_cookies, _body = self._request(
            "POST",
            "/_studio-auth/login",
            headers={"Content-Type": "application/json"},
            body=wrong_body,
        )
        self.assertEqual(status, 401)
        self.assertEqual(set_cookies, [])

        cookie = self._login()
        status, _headers, _cookies, body = self._request(
            "GET", "/", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertIn(b'<script data-wf-studio-gateway="1">', body)
        self.assertIn(b"window.fetch =", body)
        self.assertIn(b"wf-studio-token", body)
        backend_record = self.backend.records[-1]  # type: ignore[attr-defined]
        self.assertEqual(backend_record["headers"]["host"], f"127.0.0.1:{self.backend_port}")
        self.assertNotIn("authorization", backend_record["headers"])
        self.assertNotIn("cookie", backend_record["headers"])

        status, _headers, cookies, body = self._request(
            "GET", "/api/health", headers={"Cookie": cookie}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        self.assertEqual(cookies, [])

        payload = json.dumps({"value": 42}).encode("utf-8")
        status, _headers, _cookies, body = self._request(
            "POST",
            "/api/drafts/1/save",
            headers={
                "Cookie": cookie,
                "Content-Type": "application/json",
                "Origin": "https://cdn.example.invalid",
                "X-WF-Studio-Token": "studio-internal",
            },
            body=payload,
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"echo": {"value": 42}})
        backend_record = self.backend.records[-1]  # type: ignore[attr-defined]
        self.assertEqual(backend_record["body"], payload)
        self.assertEqual(backend_record["headers"]["origin"], "https://cdn.example.invalid")
        self.assertEqual(backend_record["headers"]["x-wf-studio-token"], "studio-internal")
        self.assertEqual(backend_record["headers"]["content-type"], "application/json")
        self.assertEqual(backend_record["headers"]["host"], f"127.0.0.1:{self.backend_port}")
        self.assertNotIn("authorization", backend_record["headers"])
        self.assertNotIn("cookie", backend_record["headers"])

    def test_bearer_auth_direct_proxy_and_tampered_cookie_rejected(self) -> None:
        status, headers, _cookies, body = self._request(
            "GET", "/api/health", headers={"Authorization": f"Bearer {self.ADMIN_TOKEN}"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        backend_record = self.backend.records[-1]  # type: ignore[attr-defined]
        self.assertNotIn("authorization", backend_record["headers"])

        tampered = "wf_studio_admin=9999999999.deadbeef"
        status, _headers, _cookies, _body = self._request(
            "GET", "/api/health", headers={"Cookie": tampered}
        )
        self.assertEqual(status, 401)

        status, _headers, _cookies, _body = self._request(
            "GET", "/api/health", headers={"Authorization": "Bearer wrong-token-0123456789"}
        )
        self.assertEqual(status, 401)

        status, _headers, set_cookies, _body = self._request("POST", "/_studio-auth/logout")
        self.assertEqual(status, 204)
        self.assertEqual(len(set_cookies), 1)
        self.assertIn("Max-Age=0", set_cookies[0])

    def test_backend_unavailable_returns_502(self) -> None:
        closed = ThreadingHTTPServer(("127.0.0.1", 0), _BackendHandler)
        closed_port = closed.server_address[1]
        closed.server_close()
        bad_config = gateway_mod.StudioGatewayConfig(
            admin_token=self.ADMIN_TOKEN,
            listen_host="127.0.0.1",
            listen_port=0,
            backend_host="127.0.0.1",
            backend_port=closed_port,
        )
        bad = gateway_mod.create_server(bad_config)
        port = bad.server_address[1]
        thread = threading.Thread(target=bad.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request(
                    "GET", "/api/health", headers={"Authorization": f"Bearer {self.ADMIN_TOKEN}"}
                )
                response = conn.getresponse()
                body = response.read()
                self.assertEqual(response.status, 502)
                self.assertEqual(json.loads(body)["error"], "studio backend unavailable")
            finally:
                conn.close()
        finally:
            bad.shutdown()
            bad.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
