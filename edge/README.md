# edge

`edge/` 提供对外静态 CDN 叠层路由配置模板，使原版客户端可以通过统一的 `/patch/cn/<logical-path>` 路径访问：

1. `patches/<targetVersion>/archive-*-diff/*.zip`（仅允许被 `patch-manifest.json` 明确声明的文件，只增不改）；
2. `cn/` 官方只读基线（永久只读，禁止写入或覆盖）。

## 模板说明

- `Caddyfile.v26.example`：适用于 Caddy `v2.6.x`（例如旧发行版仓库包；如需 Basic Auth 需使用 `basicauth`，无下划线）。
- `Caddyfile.v211.example`：适用于 Caddy `v2.11.x`（Caddy `v2.11.4+` 默认丢弃含下划线请求头，代理游戏 API 时需显式配置 `expected_underscore_headers`）。

> 模板内均为占位符域名与本地数据路径；正式叠层映射与 allowlist 校验脚本将在阶段 1 第二步随 `node-api` 一并补齐。
