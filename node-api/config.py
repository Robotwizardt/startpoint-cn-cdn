"""Fail-closed configuration loader for the internal DLC node API."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

CONTRACT_VERSION = "dlc-node-v1"
SEMVER_RE = re.compile(r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)$")
MIN_TOKEN_LENGTH = 16


class NodeConfigError(ValueError):
    """Raised when node-api environment configuration is invalid or unsafe."""


def parse_semver(value: str, label: str = "version") -> tuple[int, int, int]:
    if not isinstance(value, str) or len(value) > 64 or not SEMVER_RE.match(value):
        raise NodeConfigError(f"invalid {label}: expected X.Y.Z semver")
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def normalize_download_prefix(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise NodeConfigError("CLIENTS_DOWNLOAD_PREFIX must not be empty")
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    cleaned = cleaned.rstrip("/") or "/"
    segments = [seg for seg in cleaned.split("/") if seg]
    if any(seg in {".", ".."} or "\\" in seg or "\x00" in seg for seg in segments):
        raise NodeConfigError("CLIENTS_DOWNLOAD_PREFIX contains forbidden path segment")
    return "/" + "/".join(segments) if segments else "/clients"


@dataclass(frozen=True)
class NodeConfig:
    data_root: Path
    listen_host: str
    listen_port: int
    token: str
    base_version: str = "1.4.54"
    client_profile: str = "official"
    cdn_public_base_url: str = ""
    clients_download_prefix: str = "/clients"
    overlay_dir_name: str = "overlay"
    verify_edge_on_publish: bool = False
    allow_short_token_for_tests: bool = False
    max_body_bytes: int = 64 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.client_profile != "official":
            raise NodeConfigError("DLC_NODE_CLIENT_PROFILE must be locked to 'official'")
        parse_semver(self.base_version, "DLC_NODE_BASE_VERSION")
        if not self.token or not self.token.strip():
            raise NodeConfigError("DLC_NODE_TOKEN is required (fail-closed)")
        if not self.allow_short_token_for_tests and len(self.token.strip()) < MIN_TOKEN_LENGTH:
            raise NodeConfigError(f"DLC_NODE_TOKEN must be at least {MIN_TOKEN_LENGTH} characters")
        if not (0 <= self.listen_port <= 65535):
            raise NodeConfigError("DLC_NODE_LISTEN_PORT must be in 0..65535")
        if not self.data_root.is_absolute():
            raise NodeConfigError("WF_CDN_DATA_ROOT must be an absolute path")
        object.__setattr__(self, "data_root", self.data_root.resolve())
        object.__setattr__(self, "token", self.token.strip())
        object.__setattr__(
            self,
            "clients_download_prefix",
            normalize_download_prefix(self.clients_download_prefix),
        )
        if self.overlay_dir_name in {"", ".", ".."} or "/" in self.overlay_dir_name or "\\" in self.overlay_dir_name:
            raise NodeConfigError("invalid overlay directory name")

    @property
    def cn_dir(self) -> Path:
        return self.data_root / "cn"

    @property
    def store_dir(self) -> Path:
        return self.data_root / "store"

    @property
    def patches_dir(self) -> Path:
        return self.data_root / "patches"

    @property
    def releases_dir(self) -> Path:
        return self.data_root / "releases"

    @property
    def clients_dir(self) -> Path:
        return self.data_root / "clients"

    @property
    def overlay_dir(self) -> Path:
        return self.data_root / self.overlay_dir_name


def load_config(env: Mapping[str, str] | None = None) -> NodeConfig:
    source = os.environ if env is None else env
    raw_root = source.get("WF_CDN_DATA_ROOT", "").strip()
    if not raw_root:
        raise NodeConfigError("WF_CDN_DATA_ROOT is required")
    data_root = Path(raw_root).expanduser()
    if not data_root.is_absolute():
        raise NodeConfigError("WF_CDN_DATA_ROOT must be an absolute path")

    port_raw = source.get("DLC_NODE_LISTEN_PORT", "8790").strip()
    if not port_raw.isdigit() or not (1 <= int(port_raw) <= 65535):
        raise NodeConfigError("DLC_NODE_LISTEN_PORT must be in 1..65535")

    verify_raw = source.get("DLC_NODE_VERIFY_EDGE", "0").strip().lower()
    verify_edge = verify_raw in {"1", "true", "yes"}

    return NodeConfig(
        data_root=data_root,
        listen_host=source.get("DLC_NODE_LISTEN_HOST", "127.0.0.1").strip() or "127.0.0.1",
        listen_port=int(port_raw),
        token=source.get("DLC_NODE_TOKEN", ""),
        base_version=source.get("DLC_NODE_BASE_VERSION", "1.4.54").strip() or "1.4.54",
        client_profile=source.get("DLC_NODE_CLIENT_PROFILE", "official").strip() or "official",
        cdn_public_base_url=source.get("CDN_PUBLIC_BASE_URL", "").strip().rstrip("/"),
        clients_download_prefix=source.get("CLIENTS_DOWNLOAD_PREFIX", "/clients"),
        verify_edge_on_publish=verify_edge,
    )
