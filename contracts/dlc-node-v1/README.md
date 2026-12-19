# dlc-node-v1 契约

本目录定义 `startpoint-cn`（主服）与 `startpoint-cn-cdn`（CDN + DLC 节点）之间的版本化内部 HTTP 契约。

## 鉴权与网络边界

- 所有 `/internal/v1/*` 接口要求 `Authorization: Bearer <DLC_NODE_TOKEN>`（恒时比对，缺 token 或少于 16 字符拒绝启动）。
- 仅在私网、WireGuard/SSH 隧道或受限 HTTPS 反代后暴露。
- 主服配置：
  - `ASSET_MODE=remote`
  - `CDN_BASE_URL=https://<cdn-host>/patch/cn`
  - `DLC_NODE_URL=https://<dlc-node-host>`
  - `DLC_NODE_TOKEN=<shared-secret>`
  - `DLC_NODE_CLIENT_PROFILE=official`

## 端点

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/internal/v1/health` | 节点健康、契约版本、`baseVersion`、`clientProfile`、基线/工作库/客户端目录就绪态与磁盘余量 |
| `GET` | `/internal/v1/state` | 读取官方基线状态、`patches/` 版本链、已导出 `releases/` 列表、客户端包计数与忙碌状态 |
| `GET` | `/internal/v1/clients` | 只读列出 `<DATA_ROOT>/clients/` 下的 APK / IPA 分发包元数据（文件名、平台、大小、SHA-256、下载路径） |
| `POST` | `/internal/v1/validate` | 运行 `official` 客户端锁定与补丁包/引擎完整性校验 |
| `POST` | `/internal/v1/releases/build` | 原子写入 `patches/<targetVersion>/`（staging → 校验 → `patch-manifest.json` 置后），可选刷新 `overlay/` 并校验边缘可读性 |
| `GET` | `/internal/v1/releases/<version>/manifest` | 获取指定版本的 `patch-manifest.json` 与差量 Release 摘要 |
| `GET` | `/internal/v1/releases/<version>/bundle` | 拉取供主服热重载的差量 `ContentReleaseManifest` 与对象；支持 `?have=sha256:...,sha256:...` 跳过主服已有对象 |
| `POST` | `/internal/v1/releases/rollback` | 前滚式回滚：将历史 `sourceVersion` 的归档与 Release（如存在）复制封装为更高的 `targetVersion`，严禁删包复用旧号 |

## 原子发布顺序

1. 主服检查在线共斗房间护栏并锁定发布任务。
2. 主服调 `validate` 通过后调用 `releases/build`（或已落盘补丁直接进入步骤 3）。
3. 节点完成 `patches/<ver>/` 写入、`overlay/` 视图更新与边缘 HEAD/SHA-256 自检。
4. 主服从 `releases/<ver>/bundle` 拉取缺失对象与 `manifest`，逐项校验 `sha256`、`releaseDigest`、`gameCalendarUtcOffsetMinutes` 与版本单调递增。
5. 主服原子写入 `ContentObjectStore` 并切换 `current`、执行目录级冒烟校验、`reloadContentSnapshot()`、失效立绘索引并广播 `AssetUpdate`。
6. 任一步失败均保持旧版本服务（fail-closed）；重载失败时主服尝试恢复 `current` 指针。
