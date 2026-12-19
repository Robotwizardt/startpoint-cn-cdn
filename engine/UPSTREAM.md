# engine/ 上游来源

- 来源仓库：`https://github.com/Robotwizardt/startpoint-cn-mod-tools`（fork 自 `HULI-Delirium/startpoint-cn-mod-tools`）
- 分支：`master`
- 提交：`981b04960b82a2f66192a242ae049c37e5e11e0a`
- 导入方式：单次干净快照导入（`git archive` 导出现有受追踪源码，排除 `.git/` 历史、本地运行产物、版权游戏资源与机器私有配置）。
- 许可：`GPL-3.0`（见仓根 `LICENSE` 与 `NOTICE`）。

## 演进方向

后续在此目录下收编为内部 DLC 编译/校验引擎：

1. 默认锁定 `--client-profile official`，拒绝下发需要改客户端字节码的扩展词条码。
2. 退出“独立公网网站 + 独立 Basic Auth”定位，仅由 `../node-api/` 在受鉴权内部通道调用。
3. 直接以主服传来的线上 `targetVersion` 作为基准 `fromVersion`，产出符合 `patch-manifest.json`（`schema: 1`）契约的增量包与差量 Release。
