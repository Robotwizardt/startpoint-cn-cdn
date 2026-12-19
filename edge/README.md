# edge

`edge/` 提供对外静态 CDN 叠层路由与双端客户端包（APK/IPA）下载模板：

1. **`/patch/cn/*`**：优先从 `overlay/`（仅包含经 `node-api` 校验并晋升的 `archive-*-diff/*.zip`）读取，未命中再回退到永久只读的 `cn/` 官方基线。
2. **`/clients/*`**（可在 `.env` 中通过 `CLIENTS_DOWNLOAD_PREFIX` 改成任意随机前缀）：只读提供 `clients/` 目录下的 `.apk` / `.ipa` 下载包，**不暴露 `clients-manifest.json`** 或其他元数据文件。

## 模板说明

- `Caddyfile.v26.example`：适用于 Caddy `v2.6.x`（如需 Basic Auth 请使用 `basicauth`，无下划线）。
- `Caddyfile.v211.example`：适用于 Caddy `v2.11.x`（`v2.11.4+` 默认丢弃含下划线请求头，代理游戏 API 时需显式声明 `expected_underscore_headers`）。
