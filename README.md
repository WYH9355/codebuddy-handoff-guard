# codebuddy-handoff-guard

给 [WorkBuddy Code / CodeBuddy Code](https://www.codebuddy.cn/docs/cli/hooks) 用的上下文交接钩子：**上下文快满时不靠模型摘要续命，而是落一份确定性交接单，`/clear` 后新会话自动接上。**

起因：自动压缩后摘要丢掉文件原文和行号，模型只能重新 Read/Grep 把上下文再灌满，表现为「压缩 → 重读 → 再压缩」停摆循环。

## 工作方式

| 事件 | 时机 | 行为 |
|---|---|---|
| `Stop` | 回合结束（安全点） | 读 transcript 最后一次 `usage` 估算上下文用量；≥ 阈值（默认窗口 80%）→ 写交接单 + 提醒 `/clear`，**不阻塞** |
| `PreCompact` | 自动压缩即将触发 | 兜底：`exit 2` 阻止本次压缩（每会话最多一次，防死锁），同时刷新交接单 |
| `SessionStart` | 新会话 `startup` / `clear` | 发现待消费的 `PENDING.json` → 注入 `additionalContext`，让新会话先读交接单 |

交接单写入 `<项目>/.codebuddy/handoff/<session_id>.md`，内容全部从 transcript 确定性抽取，不额外调用模型、不花 token：

- 最近 8 条用户请求
- 改动过的文件及次数
- 最近 20 条执行的命令
- 最后一次 `TodoWrite` 待办（`[x]` / `[ ]`）
- 最后一条回复（截断）
- 新会话开场提示词（可直接复制）

## 安装

需要 Python 3.8+，Windows 下钩子由 Git Bash 执行。

```bash
git clone https://github.com/WYH9355/codebuddy-handoff-guard.git
cd codebuddy-handoff-guard
python install.py            # 用户级: ~/.codebuddy/hooks + ~/.codebuddy/settings.json
# 或
python install.py --project  # 项目级: <当前目录>/.codebuddy/
```

安装器是幂等的：重复执行会替换旧条目而不是叠加；修改 `settings.json` 前会自动备份为 `settings.json.bak-<时间戳>`。

装完**重启客户端**，在会话里输入 `/hooks` 确认 `PreCompact` / `SessionStart` / `Stop` 三条已启用（官方文档：hooks 在启动时做快照，直接改配置文件不会热生效）。

卸载：

```bash
python install.py --uninstall
```

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `HANDOFF_WINDOW_TOKENS` | `200000` | 上下文窗口大小 |
| `HANDOFF_STOP_PCT` | `80` | Stop 提醒阈值百分比 |
| `HANDOFF_DISABLE` | 未设置 | 设为 `1` 时所有事件直接放行 |

## 使用流程

1. 干活中 `Stop` 钩子提醒「上下文约 85%…交接单已写」。
2. 输入 `/clear`（或新开窗口启动会话）。
3. 新会话第一轮会自动收到「先读交接单」的注入，直接继续。
4. 旧会话随时可 `codebuddy --resume <session_id>` 找回。

如果忽略提醒继续在旧会话里干：下一次自动压缩触发时 `PreCompact` 会拦一次，再下一次放行（`.blocked` 标记保证不死锁）。

## 测试

离线自测（不需要启动客户端）：

```bash
python selftest.py
```

覆盖 11 组断言：低于阈值静默、超阈值提醒、去重、用量增长再提醒、SessionStart 注入与消费、同会话不消费、PreCompact 拦截/放行、手动 `/compact` 放行、无 usage 时按文件大小粗估、`HANDOFF_DISABLE`、交接单字段完整性。

端到端（真实触发自动压缩，在临时目录做）：

```bash
mkdir -p /tmp/hg_e2e && cd /tmp/hg_e2e && git init -q
CODEBUDDY_AUTOCOMPACT_PCT_OVERRIDE=1 codebuddy
```

发一句「你好」即可触发自动压缩路径，应看到 `[handoff] 已阻止自动压缩…` 且 `.codebuddy/handoff/` 出现文件。

## 已知限制

- `Stop` 的用量取自 transcript 中最后一次 assistant `message.usage`（`input_tokens + cache_read_input_tokens + cache_creation_input_tokens + output_tokens`）。字段不存在时退化为「文件字节数 / 4」粗估，提示里会标「按文件大小粗估」。**不同版本 transcript 字段可能有差异，以实测为准。**
- 交接单是结构化抽取，不做语义归纳；「未完成 / 下一步」依赖旧会话最后一次 `TodoWrite`，没有就需自己补一行。
- `PENDING.json` 存在项目目录内，24 小时内该项目的任何新会话（`startup` / `clear`）都会消费它；只想让 `/clear` 消费可把 `handle_session_start` 里的 `("startup", "clear")` 改为 `("clear",)`。
- `PreCompact` 拦截发生在回合中段，被拦后上下文仍接近上限，可能触发超限报错；因此它只是兜底，主力是 `Stop` 的提前提醒。
- Hooks 目前为 Beta，接口可能调整（v1.16.0+）。

## License

MIT
