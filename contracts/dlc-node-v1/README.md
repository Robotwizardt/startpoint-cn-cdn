# dlc-node-v1 契约

本目录定义 `startpoint-cn`（主服）与 `startpoint-cn-cdn`（CDN + DLC 节点）之间的版本化内部 HTTP 契约。

## 鉴权与网络边界

- 所有 `/internal/v1/*` 接口要求 `Authorization: Bearer <DLC_NODE_TOKEN>`（恒时比对，缺 token 或少于 16 字符拒绝启动）。
- 标准接入方式为**带内控制面 API**：由 CDN 边缘的 HTTPS 反向代理暴露路径前缀（默认 `/dlc-node`，剥离前缀后转发至 `node-api`），主服仅通过 `DLC_NODE_URL` + `DLC_NODE_TOKEN` 配置直连，无需 SSH、隧道或带外运维脚本。
- 建议在反向代理层限制仅允许主服来源 IP 访问 `/dlc-node/*`，并始终使用 HTTPS。
- 主服配置：
  - `ASSET_MODE=remote`
  - `CDN_BASE_URL=https://<cdn-host>/patch/cn`
  - `DLC_NODE_URL=https://<cdn-host>/dlc-node`
  - `DLC_NODE_TOKEN=<shared-secret>`
  - `DLC_NODE_CLIENT_PROFILE=official`

节点侧可选配置：
  - `CONTENT_SYNC_SERVER_ROOT=/path/to/startpoint-cn`（启用 `/internal/v1/releases/compile`；需已安装依赖含 `ts-node`）
  - `BUNDLE_CHECK_APK_PATH=/path/to/client.apk`（可选 `bundle-check` 缓存索引校验，索引缓存放在数据根与仓库外）

## 端点

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/internal/v1/health` | 节点健康、契约版本、`baseVersion`、`clientProfile`、基线/工作库/客户端目录就绪态、`contentSyncAvailable` 与磁盘余量 |
| `GET` | `/internal/v1/state` | 读取官方基线状态、`patches/` 版本链、已导出 `releases/` 列表、客户端包计数与忙碌状态 |
| `GET` | `/internal/v1/clients` | 只读列出 `<DATA_ROOT>/clients/` 下的 APK / IPA 分发包元数据（文件名、平台、大小、SHA-256、下载路径） |
| `POST` | `/internal/v1/validate` | 运行 `official` 客户端锁定、基线/工作库、引擎、`content-sync`、`wfx-gate`（`official` 无 `provides` 证据时 fail-closed 并附 `advisories`）、可选 `bundle-check` 与补丁清单校验 |
| `POST` | `/internal/v1/releases/build` | 原子写入 `patches/<targetVersion>/`（staging → 校验 → `patch-manifest.json` 置后），可选刷新 `overlay/` 并校验边缘可读性 |
| `POST` | `/internal/v1/releases/compile` | 将已构建的 `patches/<targetVersion>/` 通过现有 `startpoint-cn` `runContentSync`（隔离临时 `CONTENT_STORE_DIR`/`CONTENT_STATE_DIR`，`CDN_DIR=<DATA_ROOT>`）编译为 `releases/<version>/bundle.json`；逐对象 SHA-256、`releaseDigest` 与边缘校验通过后才落盘，失败 fail-closed |
| `GET` | `/internal/v1/releases/<version>/manifest` | 获取指定版本的 `patch-manifest.json` 与差量 Release 摘要 |
| `GET` | `/internal/v1/releases/<version>/bundle` | 拉取供主服热重载的差量 `ContentReleaseManifest` 与对象；支持 `?have=sha256:...,sha256:...` 跳过主服已有对象 |
| `POST` | `/internal/v1/releases/rollback` | 前滚式回滚：将历史 `sourceVersion` 的归档与 Release（如存在）复制封装为更高的 `targetVersion`，严禁删包复用旧号 |

## 原子发布顺序

1. 主服检查在线共斗房间护栏并锁定发布任务。
2. 主服调 `validate` 通过后调用 `releases/build` 写入 `patches/<ver>/` 并更新 `overlay/` 视图；随后调用 `releases/compile`（需节点配置 `CONTENT_SYNC_SERVER_ROOT` 指向同机/容器内的 `startpoint-cn` checkout 及其 `node_modules/ts-node`）。
3. 节点以 `CDN_DIR=<DATA_ROOT>`、临时隔离 `CONTENT_STORE_DIR`/`CONTENT_STATE_DIR` 直调 `runContentSync`，校验生成的 `current.json`、`releases/<ver>-<digest>/manifest.json` 与全部引用对象，原子写入 `releases/<ver>/bundle.json` 并执行边缘 HEAD/SHA-256 自检（失败回滚该 bundle）。
4. 主服从 `releases/<ver>/bundle` 拉取缺失对象与 `manifest`，逐项校验 `sha256`、`releaseDigest`、`gameCalendarUtcOffsetMinutes` 与版本单调递增。
5. 主服原子写入 `ContentObjectStore` 并切换 `current`、执行目录级冒烟校验、`reloadContentSnapshot()`、失效立绘索引并广播 `AssetUpdate`。
6. 任一步失败均保持旧版本服务（fail-closed）；重载失败时主服尝试恢复 `current` 指针。
