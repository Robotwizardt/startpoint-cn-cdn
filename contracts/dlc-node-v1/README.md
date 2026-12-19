# dlc-node-v1 契约草案

本目录定义 `startpoint-cn`（主服）与 `startpoint-cn-cdn`（CDN + DLC 节点）之间的版本化内部 HTTP 契约。

## 鉴权与网络边界

- 所有 `/internal/v1/*` 接口要求 `Authorization: Bearer <DLC_NODE_TOKEN>`。
- 推荐仅在私网、WireGuard/SSH 隧道或带来源限制的 HTTPS 反代后暴露。
- 主服配置示例：
  - `ASSET_MODE=remote`
  - `CDN_BASE_URL=https://<cdn-host>/patch/cn`
  - `DLC_NODE_URL=https://<dlc-node-host>`
  - `DLC_NODE_TOKEN=<shared-secret>`

## 端点规划（待在 node-api 实现并同步至主服）

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/internal/v1/health` | 节点健康、契约版本、`baseVersion`、`clientProfile`、磁盘余量与当前版本握手 |
| `GET` | `/internal/v1/state` | 读取官方基线状态、已存在 `patches/` 版本链、待应用版本与忙碌状态 |
| `POST` | `/internal/v1/validate` | 运行 `official` 合法性门禁与 `bundle-check`（防 `C7050/C7051`） |
| `POST` | `/internal/v1/releases/build` | 原子构建 `patches/<targetVersion>/`（先 staging 再落 `patch-manifest.json`）并校验 CDN 边缘可读 |
| `GET` | `/internal/v1/releases/<version>/manifest` | 获取补丁清单与差量 Release 描述（含 `bytes` / `sha256`） |
| `GET` | `/internal/v1/releases/<version>/bundle` | 主服拉取差量对象库/Release 包以在无全量基线的主服上热重载 |
| `POST` | `/internal/v1/releases/rollback` | 前滚式回滚：以更高 `targetVersion` 重新封装历史状态（禁止删包复用旧号） |

## 原子发布顺序

1. 主服检查在线共斗房间护栏并锁定发布任务。
2. 主服调 `validate` 通过后调用 `releases/build`。
3. 节点完成 `patches/<ver>/` 写入、边缘 `/patch/cn/` 视图更新与 HEAD/SHA-256 自检。
4. 主服从 `releases/<ver>/bundle` 拉取差量 Release 并校验摘要。
5. 主服原子切换本地 content snapshot、刷新立绘索引并广播 `AssetUpdate`。
6. 任一步失败均保持旧版本服务（fail-closed）。
