"""Token-login reverse-proxy gateway in front of the read/write `wf.studio` editor.

The CDN-hosted editor must not use HTTP Basic Auth.  It reuses the same browser
login model as the main server console:

* the operator enters the shared ``ADMIN_API_TOKEN`` value once;
* the browser stores it under ``localStorage["adminApiToken"]`` and the gateway
  also issues an HMAC-signed, HttpOnly, SameSite=Strict session cookie so
  ``<img>`` / ``media`` GETs are authenticated too;
* API clients may send ``Authorization: Bearer <token>`` directly;
* unauthenticated API requests fail closed with ``401``; HTML navigation gets a
  login page that retries the stored token and prompts again on failure.

The gateway rewrites ``Host`` to the loopback studio backend, strips the admin
credentials before forwarding, and preserves the studio write guard's
``Origin`` / ``X-WF-Studio-Token`` protections.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Mapping

COOKIE_NAME = "wf_studio_admin"
LOGIN_PATH = "/_studio-auth/login"
LOGOUT_PATH = "/_studio-auth/logout"
MIN_TOKEN_LENGTH = 16
DEFAULT_SESSION_TTL_SECONDS = 7 * 24 * 3600
DEFAULT_MAX_BODY_BYTES = 96 * 1024 * 1024
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


class StudioGatewayConfigError(ValueError):
    """Invalid gateway configuration (fail-closed)."""


def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign(expiry: int, admin_token: str) -> str:
    key = _sha256(b"wf-studio-gateway-session:" + admin_token.encode("utf-8"))
    return hmac.new(key, str(expiry).encode("ascii"), hashlib.sha256).hexdigest()


def _cookie_value(admin_token: str, expiry: int) -> str:
    return f"{expiry}.{_sign(expiry, admin_token)}"


@dataclass(frozen=True)
class StudioGatewayConfig:
    admin_token: str
    listen_host: str = "127.0.0.1"
    listen_port: int = 8792
    backend_host: str = "127.0.0.1"
    backend_port: int = 8793
    session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    # None = set Secure automatically when X-Forwarded-Proto is https.
    cookie_secure: bool | None = None

    def __post_init__(self) -> None:
        token = (self.admin_token or "").strip()
        if len(token) < MIN_TOKEN_LENGTH:
            raise StudioGatewayConfigError(
                f"STUDIO_ADMIN_TOKEN must be at least {MIN_TOKEN_LENGTH} characters"
            )
        if not (0 <= self.listen_port <= 65535):
            raise StudioGatewayConfigError("STUDIO_LISTEN_PORT must be in 0..65535")
        if not (1 <= self.backend_port <= 65535):
            raise StudioGatewayConfigError("STUDIO_BACKEND_PORT must be in 1..65535")
        if self.backend_host not in ("127.0.0.1", "localhost", "::1"):
            raise StudioGatewayConfigError("studio backend must listen on loopback")
        if self.session_ttl_seconds <= 0:
            raise StudioGatewayConfigError("session ttl must be positive")
        if self.max_body_bytes <= 0:
            raise StudioGatewayConfigError("max body bytes must be positive")
        object.__setattr__(self, "admin_token", token)


def _token_matches(presented: str, expected: str) -> bool:
    if not presented:
        return False
    return hmac.compare_digest(_sha256(presented.encode("utf-8")), _sha256(expected.encode("utf-8")))


def _login_html() -> bytes:
    page = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WF CDN · 编辑台令牌登录</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center;
         background: #0f1117; color: #e8ecf4; font: 15px/1.6 system-ui, sans-serif; }
  main { width: min(420px, 88vw); padding: 28px; border: 1px solid #2a3040;
         border-radius: 14px; background: #171b24; box-shadow: 0 18px 60px #0008; }
  h1 { margin: 0 0 8px; font-size: 20px; }
  p { margin: 0 0 18px; color: #9aa6ba; }
  label { display: block; margin-bottom: 6px; color: #c5cfdf; }
  input { width: 100%; box-sizing: border-box; padding: 10px 12px; border-radius: 8px;
          border: 1px solid #394056; background: #0f131b; color: #e8ecf4; font: inherit; }
  button { margin-top: 14px; width: 100%; padding: 10px 12px; border: 0; border-radius: 8px;
           background: #4f8cff; color: white; font: inherit; font-weight: 600; cursor: pointer; }
  button:disabled { opacity: .55; cursor: wait; }
  #msg { min-height: 22px; margin-top: 10px; color: #ff7b86; font-size: 13px; }
</style>
</head>
<body>
<main>
  <h1>WF CDN 编辑台</h1>
  <p>此面板与主服管理后台共用同一个 <code>ADMIN_API_TOKEN</code>。输入后保存在本浏览器。</p>
  <form id="login-form">
    <label for="token">管理令牌</label>
    <input id="token" name="token" type="password" autocomplete="current-password" required autofocus>
    <button id="submit" type="submit">登录编辑台</button>
    <div id="msg" role="status"></div>
  </form>
</main>
<script>
(function () {
  var KEY = "adminApiToken";
  var form = document.getElementById("login-form");
  var input = document.getElementById("token");
  var button = document.getElementById("submit");
  var msg = document.getElementById("msg");
  async function login(token) {
    var res = await fetch("/_studio-auth/login", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({token: token})
    });
    return res.ok;
  }
  async function tryStored() {
    var saved = "";
    try { saved = localStorage.getItem(KEY) || ""; } catch (e) {}
    if (!saved) return;
    button.disabled = true;
    if (await login(saved)) {
      location.reload();
      return;
    }
    try { localStorage.removeItem(KEY); } catch (e) {}
    button.disabled = false;
    msg.textContent = "已保存的令牌无效，请重新输入。";
  }
  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    var token = input.value.trim();
    if (!token) return;
    button.disabled = true;
    msg.textContent = "";
    try {
      if (!(await login(token))) {
        msg.textContent = "令牌无效，请确认与主服 ADMIN_API_TOKEN 一致。";
        button.disabled = false;
        return;
      }
      try { localStorage.setItem(KEY, token); } catch (e) {}
      location.reload();
    } catch (e) {
      msg.textContent = "登录请求失败，请稍后重试。";
      button.disabled = false;
    }
  });
  tryStored();
})();
</script>
</body>
</html>
"""
    return page.encode("utf-8")


FETCH_BRIDGE = """
<script data-wf-studio-gateway="1">
(function () {
  var KEY = "adminApiToken";
  if (window.__wfStudioFetchPatched) return;
  window.__wfStudioFetchPatched = true;
  var originalFetch = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    init = init ? Object.assign({}, init) : {};
    var headers = new Headers(init.headers || {});
    var token = "";
    try { token = localStorage.getItem(KEY) || ""; } catch (e) {}
    if (token && !headers.has("Authorization")) headers.set("Authorization", "Bearer " + token);
    init.headers = headers;
    var response = await originalFetch(input, init);
    if (response.status === 401) {
      try { localStorage.removeItem(KEY); } catch (e) {}
      location.reload();
    }
    return response;
  };
})();
</script>
"""


def _inject_bridge(body: bytes) -> bytes:
    snippet = FETCH_BRIDGE.encode("utf-8")
    lower = body.lower()
    idx = lower.find(b"</head>")
    if idx != -1:
        return body[:idx] + snippet + body[idx:]
    idx = lower.find(b"</body>")
    if idx != -1:
        return body[:idx] + snippet + body[idx:]
    return body + snippet


class _GatewayHandler(BaseHTTPRequestHandler):
    server_version = "WFStudioGateway/1"
    protocol_version = "HTTP/1.1"

    @property
    def config(self) -> StudioGatewayConfig:
        return self.server.gateway_config  # type: ignore[attr-defined]

    def log_message(self, format, *args):  # noqa: A002 - avoid noisy access logs
        return

    # -- helpers ---------------------------------------------------------
    def _send(self, status: int, body: bytes = b"", *,
              content_type: str = "application/json; charset=utf-8",
              extra_headers: list[tuple[str, str]] | None = None,
              head: bool = False) -> None:
        self.send_response(status)
        if body or status not in (204, 304):
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or []):
            self.send_header(key, value)
        self.end_headers()
        if not head and body:
            self.wfile.write(body)

    def _json(self, status: int, payload: Mapping[str, object], *,
              head: bool = False, extra_headers: list[tuple[str, str]] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, extra_headers=extra_headers, head=head)

    def _read_body(self) -> bytes | None:
        if (self.headers.get("Transfer-Encoding") or "").strip():
            self._json(400, {"error": "chunked request body is not supported"})
            return None
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return b""
        try:
            length = int(raw_length)
        except ValueError:
            self._json(400, {"error": "invalid Content-Length"})
            return None
        if length < 0 or length > self.config.max_body_bytes:
            self._json(413, {"error": "request body too large"})
            return None
        return self.rfile.read(length) if length else b""

    def _is_authenticated(self) -> bool:
        header = self.headers.get("Authorization") or ""
        if header.startswith("Bearer "):
            if _token_matches(header[len("Bearer "):].strip(), self.config.admin_token):
                return True
        raw_cookie = self.headers.get("Cookie")
        if not raw_cookie:
            return False
        cookie = SimpleCookie()
        try:
            cookie.load(raw_cookie)
        except Exception:  # noqa: BLE001 - malformed cookies are simply rejected
            return False
        morsel = cookie.get(COOKIE_NAME)
        if morsel is None:
            return False
        value = morsel.value
        expiry_raw, sep, signature = value.partition(".")
        if not sep:
            return False
        try:
            expiry = int(expiry_raw)
        except ValueError:
            return False
        if expiry < int(time.time()):
            return False
        expected = _sign(expiry, self.config.admin_token)
        return hmac.compare_digest(signature, expected)

    def _cookie_secure(self) -> bool:
        if self.config.cookie_secure is not None:
            return self.config.cookie_secure
        return (self.headers.get("X-Forwarded-Proto") or "").lower().split(",")[0].strip() == "https"

    def _session_cookie(self, value: str, *, max_age: int) -> str:
        parts = [
            f"{COOKIE_NAME}={value}",
            "Path=/",
            "HttpOnly",
            "SameSite=Strict",
            f"Max-Age={max_age}",
        ]
        if self._cookie_secure():
            parts.append("Secure")
        return "; ".join(parts)

    # -- auth endpoints --------------------------------------------------
    def _handle_login(self) -> None:
        raw = self._read_body()
        if raw is None:
            return
        token = ""
        header = self.headers.get("Authorization") or ""
        if header.startswith("Bearer "):
            token = header[len("Bearer "):].strip()
        elif raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._json(400, {"error": "invalid JSON"})
                return
            if isinstance(payload, dict) and isinstance(payload.get("token"), str):
                token = payload["token"].strip()
        if not _token_matches(token, self.config.admin_token):
            self._json(401, {"error": "unauthorized"})
            return
        expiry = int(time.time()) + self.config.session_ttl_seconds
        cookie = self._session_cookie(_cookie_value(self.config.admin_token, expiry),
                                      max_age=self.config.session_ttl_seconds)
        self._send(204, b"", extra_headers=[("Set-Cookie", cookie), ("Cache-Control", "no-store")])

    def _handle_logout(self) -> None:
        cookie = self._session_cookie("", max_age=0)
        self._send(204, b"", extra_headers=[("Set-Cookie", cookie), ("Cache-Control", "no-store")])

    def _login_page(self, *, head: bool) -> None:
        self._send(200, _login_html(), content_type="text/html; charset=utf-8",
                   extra_headers=[("Cache-Control", "no-store")], head=head)

    # -- proxy -----------------------------------------------------------
    def _proxy(self, method: str) -> None:
        body = b""
        if method in ("POST", "PUT", "PATCH"):
            read = self._read_body()
            if read is None:
                return
            body = read
        elif self.headers.get("Content-Length") not in (None, "0"):
            # GET with a body is unusual; reject rather than smuggling bytes.
            self._json(400, {"error": "request body is not allowed for this method"})
            return

        headers: dict[str, str] = {}
        for key, value in self.headers.items():
            lowered = key.lower()
            if lowered in HOP_BY_HOP or lowered in {
                "host", "authorization", "cookie", "content-length", "accept-encoding",
            }:
                continue
            headers[key] = value
        headers["Host"] = f"{self.config.backend_host}:{self.config.backend_port}"
        headers["Accept-Encoding"] = "identity"
        if method in ("POST", "PUT", "PATCH"):
            headers["Content-Length"] = str(len(body))
        forwarded_for = self.client_address[0] if self.client_address else ""
        if forwarded_for:
            headers["X-Forwarded-For"] = forwarded_for

        conn = http.client.HTTPConnection(
            self.config.backend_host, self.config.backend_port, timeout=180
        )
        try:
            conn.putrequest(method, self.path, skip_host=True, skip_accept_encoding=True)
            for key, value in headers.items():
                conn.putheader(key, value)
            conn.endheaders(body if body else None)
            upstream = conn.getresponse()
            upstream_body = upstream.read()
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            self._json(502, {"error": "studio backend unavailable", "detail": type(exc).__name__})
            return
        finally:
            conn.close()

        content_type = upstream.getheader("Content-Type") or "application/octet-stream"
        response_headers: list[tuple[str, str]] = []
        for key, value in upstream.getheaders():
            lowered = key.lower()
            if lowered in HOP_BY_HOP or lowered in {"content-length", "content-type"}:
                continue
            response_headers.append((key, value))
        if method != "HEAD" and "text/html" in content_type.lower():
            upstream_body = _inject_bridge(upstream_body)
        self._send(
            upstream.status,
            upstream_body,
            content_type=content_type,
            extra_headers=response_headers,
            head=method == "HEAD",
        )

    # -- HTTP methods ----------------------------------------------------
    def _dispatch(self, method: str) -> None:
        path = self.path.split("?", 1)[0]
        if path == LOGIN_PATH:
            if method == "POST":
                self._handle_login()
            else:
                self._json(405, {"error": "method not allowed"})
            return
        if path == LOGOUT_PATH:
            if method == "POST":
                self._handle_logout()
            else:
                self._json(405, {"error": "method not allowed"})
            return
        if method == "GET" and path == "/_studio-auth/status":
            self._json(200, {"authenticated": self._is_authenticated()})
            return
        if not self._is_authenticated():
            if method in ("GET", "HEAD") and path in ("/", "/index.html"):
                self._login_page(head=method == "HEAD")
                return
            self._json(401, {"error": "unauthorized"}, head=method == "HEAD")
            return
        self._proxy(method)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._dispatch("OPTIONS")


class _GatewayServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_server(config: StudioGatewayConfig) -> ThreadingHTTPServer:
    server = _GatewayServer((config.listen_host, config.listen_port), _GatewayHandler)
    server.gateway_config = config  # type: ignore[attr-defined]
    return server
