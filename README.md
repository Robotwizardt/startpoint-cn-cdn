# startpoint-cn-cdn

World Flipper (CN 1.4.54) 独立 **CDN 静态叠层 + 双端客户端分发 + DLC 编译节点** 部署框架。

本仓库与服务端主仓 [`Robotwizardt/startpoint-cn`](https://github.com/Robotwizardt/startpoint-cn) 采用类似前后端分离的双仓架构：

- **`startpoint-cn`（主服 + 统一控制台）**：游戏协议、共斗、存档、唯一控制面鉴权与管理后台（`/admin/`）。
- **`startpoint-cn-cdn`（本仓）**：托管官方只读基线 `cn/`、可写增量叠层 `patches/`、`overlay/`、展开工作库 `store/`、客户端安装包 `clients/`（`.apk` / `.ipa`）、内部 DLC 编译引擎与受鉴权 Control API。

两边通过环境变量与 `contracts/dlc-node-v1/` 契约耦合。

## 目录结构

```text
startpoint-cn-cdn/
├── contracts/dlc-node-v1/   # 与主服共享的版本化接口契约（JSON Schema + 说明）
├── deploy/                  # .env.example、Compose、systemd 与初始化/校验脚本
│   └── scripts/             # run_node_api.py、init_node.py、verify_baseline.py
├── edge/                    # Caddy v2.6 / v2.11 叠层与 APK/IPA 下载模板
├── engine/                  # Python DLC 编译与校验引擎（来源见 engine/UPSTREAM.md）
└── node-api/                # 受鉴权内部 Control API（纯标准库，仅对主服开放）
```

## 外部数据目录契约（不入库）

本仓库不包含任何官方资源包或客户端二进制。部署者在宿主机自备数据目录并挂载：

```text
<DATA_ROOT>/
├── cn/        # 部署者自备官方 1.4.54 基线（永久只读挂载 :ro）
├── store/     # 展开的可读写工作库（由引擎按需从 cn/ 物化）
├── patches/   # 版本化 DLC 补丁包（patches/<targetVersion>/patch-manifest.json）
├── overlay/   # node-api 晋升后的已校验 inner ZIP（由 edge/ 优先于 cn/ 分发）
├── releases/  # 供主服拉取的差量 ContentReleaseManifest 与对象包
└── clients/   # 对外分发的 Android .apk / iOS .ipa 及可选 clients-manifest.json
```

### 快速自检与启动

```bash
# 1. 初始化外部数据目录（不改动 cn/）
python3 deploy/scripts/init_node.py --data-root /srv/wf-cdn-data

# 2. 只读校验官方基线（可选传 --sha256-file）
python3 deploy/scripts/verify_baseline.py --data-root /srv/wf-cdn-data

# 3. 复制并填写环境变量
cp deploy/.env.example deploy/.env

# 4. 启动受鉴权内部控制面
python3 deploy/scripts/run_node_api.py

# 5. 运行 node-api 单元测试
python3 -m unittest discover -s node-api/tests -v
```

### `clients/clients-manifest.json` 可选元数据格式

把 `.apk` / `.ipa` 放入 `<DATA_ROOT>/clients/` 即可自动被 `GET /internal/v1/clients` 扫描并计算 SHA-256；如需附加版本号和说明，可放同级 `clients-manifest.json`（不会被 `edge/` 暴露给公网下载）：

```json
{
  "clients": {
    "MyServer-Android.apk": {
      "version": "1.8.1",
      "label": "Android 原版客户端"
    },
    "MyServer-iOS.ipa": {
      "version": "1.8.4",
      "label": "iOS 原版客户端"
    }
  }
}
```

## ���心约束

- 官方基线 `cn/` 永远只读；自制热更一律写入 `patches/<targetVersion>/` 并经校验晋升 `overlay/`。
- 热更版本号只进不退；回滚必须前滚到更高版本号覆盖。
- 面向原版客户端（iOS `1.8.4` / Android `1.8.1`）默认锁定 `clientProfile=official`。
- `node-api` 强制校验 `DLC_NODE_TOKEN`（≥ 16 字符），禁止无鉴权暴露公网。
- 发布时序必须先让 CDN 边缘可通过 HEAD/GET + SHA-256 校验，再通知主服切换版本并广播客户端。

## 许可证

遵循 `GPL-3.0`（见 [LICENSE](./LICENSE) 与 [NOTICE](./NOTICE)）。
