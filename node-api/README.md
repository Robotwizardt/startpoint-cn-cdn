# node-api

`node-api/` 是 `startpoint-cn-cdn` 的受鉴权内部控制面进程（Python 标准库 `ThreadingHTTPServer`，零额外 Web 框架依赖）。

## 已实现端点

所有 `/internal/v1/*` 路由强制要求 `Authorization: Bearer <DLC_NODE_TOKEN>`（SHA-256 恒时比对）：

- `GET /internal/v1/health`：握手、契约版本、`baseVersion`、`clientProfile`、目录就绪态、磁盘余量与引擎可用性。
- `GET /internal/v1/state`：`patches/` 版本链、`releases/` 列表、客户端包计数与忙碌状态。
- `GET /internal/v1/clients`：只读扫描 `clients/` 下非符号链接的 `.apk` / `.ipa` 并附带缓存 SHA-256 与可选元数据。
- `POST /internal/v1/validate`：`official` 锁、基线/工作库/引擎/补丁清单校验。
- `POST /internal/v1/releases/build`：原子写入 `patches/<ver>/`（staging → `patch-manifest.json` 置后）、晋升 `overlay/`、可选写入 `releases/<ver>/bundle.json` 并执行边缘校验。
- `GET /internal/v1/releases/<ver>/manifest`：读取补丁清单与 Release bundle 摘要。
- `GET /internal/v1/releases/<ver>/bundle?have=...`：按主服已有摘要过滤，返回缺失的 content-addressed 对象与 `manifest`。
- `POST /internal/v1/releases/rollback`：前滚式回滚到更高版本号（禁止删包复用旧号）。

## 启动与测试

Docker Compose（推荐）：在 `deploy/` 下复制 `.env.example` 为 `.env`，然后 `docker compose up -d --build`。

本机直接运行：

```bash
python3 deploy/scripts/run_node_api.py
python3 -m unittest discover -s node-api/tests -v
```

对外暴露统一由 `edge/` Caddy 的 `/dlc-node/*` 反向代理完成（剥离前缀后转发到 `node-api`），`node-api` 自身只监听回环/私网地址。
