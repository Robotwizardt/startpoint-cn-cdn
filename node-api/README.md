# node-api

`node-api/` 将作为 `startpoint-cn-cdn` 的极薄内部控制面进程（占位骨架，待阶段 1 第二步实现）。

## 设计原则

- **不重写底层算法**：所有二进制 `orderedmap`、AMF3 技能脚本、立绘/ETC1、语音、`C7050/C7051` 门禁检查一律调用 `../engine/`。
- **默认安全关闭**：缺少 `DLC_NODE_TOKEN`、基线 `cn/` 未校验通过、或 `clientProfile != official` 时拒绝启动/拒绝构建。
- **仅对主服开放**：默认监听 `127.0.0.1:8790`（或私网网卡），通过反代/隧道 + Bearer Token 接入主服 `/api/dlc/*`。
- **强契约对齐**：请求/响应结构严格遵循 `../contracts/dlc-node-v1/`。
- **原子性与幂等性**：构建先写 staging 目录，全部校验（含边缘可读性与 SHA-256）通过后再原子发布 `patch-manifest.json`。
