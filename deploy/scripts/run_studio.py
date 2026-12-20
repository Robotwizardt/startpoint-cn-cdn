#!/usr/bin/env python3
"""Run the CDN-hosted Mod studio: internal `wf.studio` backend + token-login gateway.

The gateway listens on STUDIO_LISTEN_HOST:STUDIO_LISTEN_PORT (default 8792) and
proxies authenticated requests to the loopback-only studio backend
(127.0.0.1:STUDIO_BACKEND_PORT, default 8793).  No HTTP Basic Auth is used.
"""
from __future__ import annotations

import importlib
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _log(message: str) -> None:
    print(f"[studio] {message}", flush=True)


def _parse_origins(raw: str) -> list[str]:
    origins: list[str] = []
    for item in raw.split(","):
        value = item.strip().rstrip("/")
        if not value:
            continue
        if not (value.startswith("https://") or value.startswith("http://")):
            raise ValueError("STUDIO_ALLOWED_ORIGINS must contain http(s) origins")
        if value not in origins:
            origins.append(value)
    if not origins:
        raise ValueError("STUDIO_ALLOWED_ORIGINS is required for studio write protection")
    return origins


def _resolve_store(data_root: Path) -> Path:
    override = os.environ.get("STUDIO_STORE_DIR", "").strip()
    if override:
        return Path(override).resolve()
    candidate = data_root / "store" / "production" / "upload"
    if candidate.is_dir():
        return candidate
    return (data_root / "store").resolve()


def _build_backend_command(
    *, store: Path, static_root: Path, base_version: str, origins: list[str],
    official_root: Path | None = None,
) -> list[str]:
    if not static_root.is_dir() or not (static_root / "index.html").is_file():
        raise RuntimeError(
            f"studio frontend is not built at {static_root} (build engine/studio with npm run build)"
        )
    if not store.is_dir():
        raise RuntimeError(f"studio store does not exist: {store}")
    cmd = [
        sys.executable,
        "-m",
        "wf.studio",
        "--host",
        "127.0.0.1",
        "--port",
        os.environ.get("STUDIO_BACKEND_PORT", "8793").strip() or "8793",
        "--store",
        str(store),
        "--base-version",
        base_version,
        "--no-chain",
        "--static",
        str(static_root),
    ]
    for origin in origins:
        cmd.extend(["--allow-origin", origin])
    server_candidates = [
        Path(os.environ.get("STUDIO_SERVER_DIR", "").strip())
        if os.environ.get("STUDIO_SERVER_DIR", "").strip()
        else Path("/server"),
    ]
    server_dir: Path | None = None
    for candidate in server_candidates:
        if candidate.is_dir() and (
            (candidate / "package.json").is_file() or (candidate / "src").is_dir()
        ):
            server_dir = candidate.resolve()
            break
    if official_root is not None:
        cmd.extend(["--official-root", str(official_root)])
    if server_dir is not None:
        cmd.extend(["--server-dir", str(server_dir)])
        manifest = server_dir / "assets" / "asset-patch" / "manifest.json"
        if manifest.is_file():
            cmd.extend([
                "--manifest",
                str(manifest),
                "--zip-dir",
                str(manifest.parent),
                "--tip",
                base_version,
            ])
    if os.environ.get("STUDIO_PREWARM", "1").strip().lower() in {"0", "false", "no"}:
        cmd.append("--no-prewarm")
    return cmd


def _wait_backend(host: str, port: int, proc: subprocess.Popen[bytes], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    url = f"http://{host}:{port}/api/health"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return True
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.5)
    return False


def main() -> int:
    env = os.environ
    data_root = Path(env.get("WF_CDN_DATA_ROOT", "/data")).resolve()
    store = _resolve_store(data_root)
    static_root = Path(env.get("STUDIO_STATIC_DIR", str(ROOT / "engine" / "studio" / "dist"))).resolve()
    base_version = env.get("STUDIO_BASE_VERSION", "1.4.54").strip() or "1.4.54"
    official_root_raw = env.get("STUDIO_OFFICIAL_ROOT", "").strip()
    official_root: Path | None = None
    if official_root_raw:
        official_root = Path(official_root_raw).resolve()
        if not official_root.is_dir():
            print(f"ERROR: STUDIO_OFFICIAL_ROOT does not exist: {official_root}", file=sys.stderr, flush=True)
            return 2
    elif (data_root / "cn").is_dir():
        official_root = (data_root / "cn").resolve()

    admin_token = (env.get("STUDIO_ADMIN_TOKEN") or env.get("ADMIN_API_TOKEN") or "").strip()
    try:
        origins = _parse_origins(env.get("STUDIO_ALLOWED_ORIGINS", ""))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 2
    try:
        backend_port = int(env.get("STUDIO_BACKEND_PORT", "8793").strip() or "8793")
        listen_port = int(env.get("STUDIO_LISTEN_PORT", "8792").strip() or "8792")
    except ValueError:
        print("ERROR: STUDIO_LISTEN_PORT / STUDIO_BACKEND_PORT must be integers", file=sys.stderr, flush=True)
        return 2

    drafts_dir = env.get("WF_STUDIO_DRAFTS", "").strip()
    if drafts_dir:
        try:
            Path(drafts_dir).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"WARN: cannot create WF_STUDIO_DRAFTS {drafts_dir}: {exc}", file=sys.stderr, flush=True)

    gateway_module = importlib.import_module("node-api.studio_gateway")
    try:
        gateway_config = gateway_module.StudioGatewayConfig(
            admin_token=admin_token,
            listen_host=env.get("STUDIO_LISTEN_HOST", "127.0.0.1").strip() or "127.0.0.1",
            listen_port=listen_port,
            backend_host="127.0.0.1",
            backend_port=backend_port,
        )
    except gateway_module.StudioGatewayConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 2

    try:
        backend_cmd = _build_backend_command(
            store=store, static_root=static_root, base_version=base_version, origins=origins,
            official_root=official_root,
        )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 2

    child_env = env.copy()
    child_env["PYTHONPATH"] = str(ENGINE) + (
        os.pathsep + child_env["PYTHONPATH"] if child_env.get("PYTHONPATH") else ""
    )
    _log(
        f"starting studio backend on 127.0.0.1:{backend_port} store={store} version={base_version} "
        f"official_root={official_root or '(profile default)'}"
    )
    backend = subprocess.Popen(backend_cmd, cwd=str(ENGINE), env=child_env, stdin=subprocess.DEVNULL)
    if not _wait_backend("127.0.0.1", backend_port, backend, timeout=180):
        if backend.poll() is None:
            backend.terminate()
            try:
                backend.wait(timeout=10)
            except subprocess.TimeoutExpired:
                backend.kill()
        print(f"ERROR: studio backend failed to become ready (exit={backend.returncode})", file=sys.stderr, flush=True)
        return 1

    gateway = gateway_module.create_server(gateway_config)
    stop_event = threading.Event()

    def request_stop(signum, _frame):
        _log(f"received signal {signum}, stopping")
        stop_event.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    gateway_thread = threading.Thread(target=gateway.serve_forever, name="studio-gateway", daemon=True)
    gateway_thread.start()
    _log(
        f"studio gateway listening on {gateway_config.listen_host}:{gateway_config.listen_port} "
        f"(token login, origins={','.join(origins)})"
    )

    exit_code = 0
    try:
        while not stop_event.wait(1.0):
            if backend.poll() is not None:
                print(f"ERROR: studio backend exited unexpectedly with {backend.returncode}", file=sys.stderr, flush=True)
                exit_code = 1
                break
    finally:
        gateway.shutdown()
        gateway.server_close()
        gateway_thread.join(timeout=5)
        if backend.poll() is None:
            backend.terminate()
            try:
                backend.wait(timeout=10)
            except subprocess.TimeoutExpired:
                backend.kill()
                backend.wait(timeout=5)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
