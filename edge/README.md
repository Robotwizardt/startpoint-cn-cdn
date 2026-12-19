# edge

`edge/` 提供对外静态 CDN 叠层、双端客户端包（APK/IPA）下载与 DLC 节点控制面反向代理模板：

1. **`/dlc-node/*`**：去掉公共路径前缀后反向代理到 `node-api`（默认 `127.0.0.1:8790`；Compose 内为 `node-api:8790`），由 `node-api` 强制校验 `Authorization: Bearer <DLC_NODE_TOKEN>`。主服只需配置 `DLC_NODE_URL=https://<cdn-domain>/dlc-node`。
2. **`/patch/cn/*`**：优先从 `overlay/`（仅包含经 `node-api` 校验并晋升的 `archive-*-diff/*.zip`）读取，未命中再回退到永久只读的 `cn/` 官方基线。
3. **`/clients/*`**（可通过 `CLIENTS_DOWNLOAD_PREFIX` 改成任意路径，不要带尾斜杠）：只读提供 `clients/` 目录下的 `.apk` / `.ipa` 下载包，**不暴露 `clients-manifest.json`** 或其他元数据文件。

## 模板说明

- `Caddyfile`：`deploy/docker-compose.yml` 使用的通用模板，站点地址由 `CDN_SITE_ADDRESS` 控制（默认 `:80`）。
- `Caddyfile.v26.example`：适用于 Caddy `v2.6.x`（如需 Basic Auth 请使用 `basicauth`，无下划线）。
- `Caddyfile.v211.example`：适用于 Caddy `v2.11.x`（`v2.11.4+` 默认丢弃含下划线请求头，代理游戏 API 时需显式声明 `expected_underscore_headers`）。

## 环境变量

| 变量 | 默认值 | 作用 |
|---|---|---|
| `CDN_SITE_ADDRESS` | `:80` | 通用模板的站点地址；仅在容器可占用 80/443 时填真实域名以启用自动 HTTPS |
| `DLC_NODE_PUBLIC_PREFIX` | `/dlc-node` | 对主服暴露的 DLC 控制面路径前缀（会剥离后转发） |
| `DLC_NODE_UPSTREAM` | `127.0.0.1:8790`（通用模板为 `node-api:8790`） | `node-api` 上游地址 |
| `CLIENTS_DOWNLOAD_PREFIX` | `/clients` | APK/IPA 下载路径前缀，需与主服/客户端链接保持一致 |

## 合并到已有 Caddy 站点

- 在现有站点块内新增上述三条 `handle_path` 路由即可，不要删除原有的旧 APK/IPA 下载路由（例如 `/_wf_*` 链接）；
- 修改后先执行 `caddy validate`，再优雅重载，避免影响同机其他站点；
- `/srv/wf-cdn/cn/` 永远只读，`overlay/` 由 `node-api` 发布晋升，不要手工改基线。
