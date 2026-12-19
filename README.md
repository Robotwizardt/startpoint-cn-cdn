# startpoint-cn-cdn

World Flipper (CN 1.4.54) 独立 **CDN 静态叠层 + DLC 编译节点** 部署框架。

本仓库与服务端主仓 [`Robotwizardt/startpoint-cn`](https://github.com/Robotwizardt/startpoint-cn) 采用类似前后端分离的双仓架构：

- **`startpoint-cn`（主服 + 统一控制台）**：游戏协议、共斗、存档、唯一控制面鉴权与管理后台（`/admin/`）。
- **`startpoint-cn-cdn`（本仓）**：托管官方只读基线 `cn/`、可写增量叠层 `patches/`、展开工作库 `store/`、内部 DLC 编译引擎与受鉴权 Control API。

两边通过环境变量与 `contracts/dlc-node-v1/` 契约耦合，不直接耦合数据库或跨机器共享代码目录。

## 当前状态

已完成**仓库框架与 `engine/` 源码基线导入**（阶段 1 骨架）；以下模块将在下一阶段按契约落地：

- `node-api/`：内部受鉴权 HTTP Control API（当前为接口边界说明）。
- `edge/`：Caddy 静态叠层路由模板（待补齐 `patches/<ver>/` 合并视图与自动校验）。
- `deploy/`：Compose / systemd 部署骨架（待接入 `node-api` 容器镜像与自动物化脚本）。

## 目录结构

```text
startpoint-cn-cdn/
├── contracts/dlc-node-v1/   # 与主服共享的版本化接口契约
├── deploy/                  # .env.example、Compose 与 systemd 模板
├── edge/                    # Caddy v2.6 / v2.11 静态叠层模板
├── engine/                  # Python DLC 编译与校验引擎（来源见 engine/UPSTREAM.md）
└── node-api/                # 内部 Control API（仅对主服开放）
```

## 外部数据目录契约（不入库）

本仓库不包含任何受版权保护的官方资源包。部署者需在宿主机自备外部数据目录并挂载：

```text
<DATA_ROOT>/
├── cn/        # 部署者自备官方 1.4.54 基线（永久只读挂载 :ro）
├── store/     # 展开的可读写工作库（可由引擎从 cn/ 自动物化）
├── patches/   # 自制增量 DLC 叠层（patches/<targetVersion>/）
└── releases/  # 供主服拉取的差量内容发布产物（不含官服全量基线）
```

如后续用于自建扩容或迁移，可通过 `CDN_BOOTSTRAP_SOURCE`（可选环境变量）对接私有源；默认流程只读取本地挂载目录。

## 核心约束

- 官方基线 `cn/` 永远只读；自制热更一律写入 `patches/<targetVersion>/`。
- 热更版本号只进不退；回滚必须前滚到更高版本号覆盖。
- 面向原版客户端（iOS `1.8.4` / Android `1.8.1`）默认锁定 `clientProfile=official`。
- `node-api` 禁止无鉴权暴露至公网，仅对主服控制面开放（`DLC_NODE_TOKEN` + 内网/隧道/反代 TLS）。
- 发布时序必须先让 CDN 边缘可正常返回新包（HEAD/SHA-256 校验通过），再通知主服切换线上版本并广播客户端。

## 许可证

遵循 `GPL-3.0`（见 [LICENSE](./LICENSE) 与 [NOTICE](./NOTICE)）。
