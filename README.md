# startpoint-cn-cdn

World Flipper (CN 1.4.54) 独立 **CDN 静态叠层 + 双端客户端分发 + DLC 编译节点** 部署框架。

本仓库与服务端主仓 [`Robotwizardt/startpoint-cn`](https://github.com/Robotwizardt/startpoint-cn) 采用前后端分离的双仓架构：

- **`startpoint-cn`（主服 + 统一控制台）**：游戏协议、共斗、存档、唯一控制面鉴权与管理后台（`/admin/`）。
- **`startpoint-cn-cdn`（本仓）**：托管官方只读基线 `cn/`、可写增量叠层 `patches/`、`overlay/`、展开工作库 `store/`、客户端安装包 `clients/`（`.apk` / `.ipa`）、DLC 编译引擎与受鉴权 Control API。

两边只通过 **URL + Token** 配置直连，不需要 SSH、隧道或带外脚本：

```text
玩家客户端
  ├─ 游戏 API/TCP  → 主服 startpoint-cn
  └─ 热更 / 下载包 → https://<cdn-domain>/patch/cn/...
                     https://<cdn-domain>/clients/*.apk|*.ipa

主服 startpoint-cn
  ├─ CDN_BASE_URL=https://<cdn-domain>/patch/cn
  └─ DLC_NODE_URL=https://<cdn-domain>/dlc-node
     DLC_NODE_TOKEN=<shared-secret>
            │ HTTPS + Authorization: Bearer <token>
            ▼
startpoint-cn-cdn（edge Caddy + studio）
  ├─ /             → studio 编辑台（令牌登录，与主服 ADMIN_API_TOKEN 同值）
  ├─ /api/*        → studio 编辑台后端（Bearer / 登录 Cookie 鉴权）
  ├─ /dlc-node/* → node-api（去掉前缀后转发，Bearer 鉴权）
  ├─ /patch/cn/* → overlay/ 优先，未命中回退只读 cn/
  └─ /clients/*  → 仅放行 *.apk / *.ipa
```

## 目录结构

```text
startpoint-cn-cdn/
├── contracts/dlc-node-v1/   # 与主服共享的版本化接口契约（JSON Schema + 说明）
├── deploy/                  # .env.example、Compose、Dockerfile、systemd 与初始化/校验脚本
│   ├── Dockerfile.node-api  # Node 22 + Python 3 + 构建好的 studio 前端镜像
│   └── scripts/             # run_node_api.py、run_studio.py、init_node.py、verify_baseline.py、docker_entrypoint.py
├── edge/                    # 通用 Caddyfile 与 Caddy v2.6 / v2.11 叠层模板
├── engine/                  # Python DLC 编译与校验引擎（来源见 engine/UPSTREAM.md）
└── node-api/                # 受鉴权 Control API（Python 标准库实现）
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
├── clients/   # 对外分发的 Android .apk / iOS .ipa 及可选 clients-manifest.json
└── work/      # studio 草稿 work/studio-drafts/ 与交付输出 work/studio-deliveries/
```

## 三步部署（Docker Compose）

### 1. 准备外部资源

```bash
export WF_CDN_DATA_ROOT=/srv/wf-cdn-data

# 放入部署者自备的官方 1.4.54 基线（必须包含 entities/）
mkdir -p "$WF_CDN_DATA_ROOT"
# 将官方 cn/ 内容放到 "$WF_CDN_DATA_ROOT/cn/"

# 放入 APK / IPA 客户端包（可选放 clients-manifest.json 提供版本说明）
mkdir -p "$WF_CDN_DATA_ROOT/clients"
# 例如：
# cp WF-Android.apk "$WF_CDN_DATA_ROOT/clients/"
# cp WF-iOS.ipa    "$WF_CDN_DATA_ROOT/clients/"

# 创建可写目录与可选 clients-manifest.json（不会改动 cn/）
python3 deploy/scripts/init_node.py --data-root "$WF_CDN_DATA_ROOT"

# 可选：只读校验基线
python3 deploy/scripts/verify_baseline.py --data-root "$WF_CDN_DATA_ROOT"
```

### 2. 填写配置并启动

```bash
cd deploy
cp .env.example .env
# 编辑 .env，至少设置：
#   WF_CDN_DATA_ROOT=<上面的绝对路径>
#   DLC_NODE_TOKEN=<openssl rand -hex 32 生成的同一个密钥>
#   CDN_SITE_ADDRESS=:80（放在已有反向代理后）或你的真实域名
#   CDN_PUBLIC_BASE_URL=https://<cdn-domain>/patch/cn
#   CLIENTS_DOWNLOAD_PREFIX=/clients
docker compose up -d --build
```

启动后：

- `edge` 默认监听 `127.0.0.1:8080`（HTTP，供本机测试或前置反向代理）；
- `node-api` 仅发布在 `127.0.0.1:8790`，由 `edge` 通过 `/dlc-node/*` 反向代理暴露；
- 容器启动时会自动执行 `init_node.py` 检查 `cn/` 并初始化可写目录；
- 如需启用完整 `content:sync` 编译，把 `CONTENT_SYNC_HOST_DIR` 设为已安装依赖（含 `node_modules/ts-node`）的 `startpoint-cn` checkout 路径，容器会只读挂载到 `/server` 并自动开启 `/internal/v1/releases/compile`。
- 如宿主机 `8790` 已被其他服务占用，同时修改 `.env` 中的 `DLC_NODE_LISTEN_PORT`、`DLC_NODE_HOST_PORT` 与 `DLC_NODE_UPSTREAM`（例如统一改为 `8791`）。

### 3. 主服只填地址与密钥

在 `startpoint-cn` 的 `.env` 中配置：

```dotenv
ASSET_MODE=remote
CDN_BASE_URL=https://<cdn-domain>/patch/cn
DLC_NODE_URL=https://<cdn-domain>/dlc-node
DLC_NODE_TOKEN=<与 CDN 节点相同的密钥>
DLC_NODE_CLIENT_PROFILE=official
```

重启一次主服后，`/api/dlc/status` 会完成握手校验，`/admin/` 的「DLC 中心」即可管理版本、校验与发布。

### 4. CDN 域名上的 Mod 编辑台（令牌登录）

`deploy/docker-compose.yml` 的 `studio` 服务会把 `engine/wf/studio` 后端和构建好的前端暴露到 CDN 域名的根路径：

- `https://<cdn-domain>/`、`/assets/*`、`/api/*`、`/_studio-auth/*` 由令牌登录网关代理；
- **不使用 HTTP Basic Auth**；在 `deploy/.env` 把 `STUDIO_ADMIN_TOKEN` 设置成与主服 `ADMIN_API_TOKEN` 相同的值；
- 首次打开弹出令牌登录页，验证通过后保存在浏览器 `localStorage`（`adminApiToken`，与主服后台同款），并设置 HttpOnly/Cookie 让立绘等图片 GET 也能通过鉴权；
- API 调用仍可用 `Authorization: Bearer <STUDIO_ADMIN_TOKEN>` 直接访问；未授权请求返回 `401`；
- 写入请求继续经过 `wf.studio` 的 `X-WF-Studio-Token`、`Origin`、`Host` 和 `application/json` 防护；`STUDIO_ALLOWED_ORIGINS` 必须填 CDN 公网 Origin（如 `https://<cdn-domain>`）；
- 草稿与交付输出持久化在 `<DATA_ROOT>/work/`（Compose 挂到 `/app/engine/work`）；原编辑台域名可保留作回滚，验证后再改为跳转。

## 接入已有 Caddy 站点（v2.6 / v2.11）

如果 CDN 边缘由宿主机上已有的 Caddy 托管，可直接参考 [edge/Caddyfile.v26.example](./edge/Caddyfile.v26.example) 或 [edge/Caddyfile.v211.example](./edge/Caddyfile.v211.example)，在现有站点块内新增三条路由：

1. `handle_path /dlc-node/* { reverse_proxy 127.0.0.1:8790 }`
2. `/patch/cn/*`：`overlay/` 优先，未命中回退只读 `cn/`
3. `/clients/*`：仅放行 `.apk` / `.ipa`，其余返回 `404`

注意事项：

- **不要删除已有站点块里的旧 APK/IPA 下载路由**（例如原先的 `/_wf_*` 链接），新路由只是新增入口；
- `/srv/wf-cdn/cn/` 官方基线永远只读，绝不修改；
- 修改 Caddyfile 后先 `caddy validate` 再优雅重载，避免影响同机其他站点；
- 客户端首次整包下载继续走原基线/旧链接，不受叠层影响。

## 本机无 Docker 运行

```bash
# 1. 初始化并校验外部数据目录
python3 deploy/scripts/init_node.py --data-root /srv/wf-cdn-data
python3 deploy/scripts/verify_baseline.py --data-root /srv/wf-cdn-data

# 2. 复制并填写环境变量（按需设置 CONTENT_SYNC_SERVER_ROOT 等）
cp deploy/.env.example deploy/.env

# 3. 启动受鉴权 Control API（仅监听 127.0.0.1:8790）
set -a && . deploy/.env && set +a
python3 deploy/scripts/run_node_api.py

# 4. 用 edge/Caddyfile.v26.example 或现有 Caddy 反向代理 /dlc-node/*
```

## `clients/clients-manifest.json` 可选元数据格式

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

## 测试

```bash
python3 -m unittest discover -s node-api/tests -v
```

## 核心约束

- 官方基线 `cn/` 永远只读；自制热更一律写入 `patches/<targetVersion>/` 并经校验晋升 `overlay/`。
- 热更版本号只进不退；回滚必须前滚到更高版本号覆盖。
- 面向原版客户端（iOS `1.8.4` / Android `1.8.1`）默认锁定 `clientProfile=official`。
- `node-api` 强制校验 `DLC_NODE_TOKEN`（≥ 16 字符），通过 HTTPS 反向代理路径前缀暴露，禁止无鉴权裸奔公网。
- 发布时序必须先让 CDN 边缘可通过 HEAD/GET + SHA-256 校验，再通知主服切换版本并广播客户端。

## 许可证

遵循 `GPL-3.0`（见 [LICENSE](./LICENSE) 与 [NOTICE](./NOTICE)）。
