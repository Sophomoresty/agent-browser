# agent-browser-cli

Agent-facing managed Chrome CLI. 默认输出 `ab.envelope.v1` JSON, 人类说明不是主入口.

## 固定入口

```bash
agent-browser-cli bridge-up --compact
agent-browser-cli bridge-health --compact
agent-browser-cli schema --compact
```

## 浏览器隔离与路径契约

- 用户 Chrome 不被直接控制.
- Managed Chrome profile 默认在 Windows LocalAppData 下的 `CodexChrome`.
- 扩展源在 `$HOME/.local/share/agent-browser-cli/managed-extension`, 运行前同步到 Windows 可加载目录.
- Chrome 启动参数里的 `--user-data-dir` 与 `--load-extension` 必须是 Windows 路径, 由 `agent-browser-cli extension-path --compact` 和 `bridge-health` 验证.
- cookie 通过显式 `cookie-sync` 从用户 Chrome 或 live extension 同步到 managed Chrome.

## Agent 主路径

```bash
# 启动与诊断
agent-browser-cli bridge-up --compact
agent-browser-cli bridge-health --compact
agent-browser-cli audit --compact
agent-browser-cli usage-audit --session <session.jsonl|dir> --strict --compact

# tab hygiene, 只清理 agent-owned / transient tabs
agent-browser-cli browser-hygiene --phase pre --execute --compact
agent-browser-cli browser-hygiene --phase post --execute --compact

# target lease, 给 jsh/agent 工具分配同一 managed Chrome tab
agent-browser-cli target resolve --target https://example.com --open-policy reuse-or-new --owner jsh --purpose cdp --compact
agent-browser-cli target release --lease-id <lease-id> --close --compact

# cookie 同步
agent-browser-cli cookie-sync --domain example.com --dry-run --compact
agent-browser-cli cookie-sync --domain example.com --execute --compact

# 页面观察和轻动作 (facade)
agent-browser-cli go https://example.com --agent
agent-browser-cli look --agent
agent-browser-cli do @e1 get --agent
agent-browser-cli do @e1 click --agent
agent-browser-cli do @e1 fill --value value --agent
agent-browser-cli do @e2 select --value "large" --agent
agent-browser-cli do @e3 check --agent
agent-browser-cli do @e4 hover --agent
agent-browser-cli do @e5 upload --value /path/to/file --agent
agent-browser-cli do @e6 click --wait "#result" --agent
agent-browser-cli do "#inner" fill --frame "iframe#app" --value x --agent

# 下载与 fetch
agent-browser-cli task download <url> --out-dir <dir> --filename <name> --compact
agent-browser-cli fetch <url> --agent
agent-browser-cli eval '<js>' --agent

# 原始 CDP
agent-browser-cli browser-cdp-command Browser.getVersion --compact

# 会话用法审计, P3+ 发现会在 strict 下失败
agent-browser-cli usage-audit --session <session.jsonl|dir> --strict --compact
```

## 成功标准

- `bridge-health.ok=true`.
- `managedExtension.ok=true` 且 `managedExtension.windows_path` 为 Windows 路径.
- `extension_target_count>=1`.
- cookie sync 执行后目标 domain 在 managed Chrome 中可复用.
- 下载以文件落盘和大小稳定为准.
- 结构化页面数据优先 `task extract`, 不用连续 `look/fetch` 替代.
- API/JS/replay/token trace 最多用 `fetch` 建 baseline, 后续切 `jsh`.
- `usage-audit --strict` 中 P3+ finding 必须修复后才能收口.
- `tabs-cleanup --dry-run` 只读; `--execute` 才能关闭 tab 或写 lease/ownership state.
- `target release` 未命中 lease/owned target 时必须 `ok=false`, 不允许误报释放成功.


## Runtime policy

AB 默认只执行 native managed-Chrome 能力. `network start/list/inspect/diff/body/command` 与 `correlate` 是当前 native reverse-runtime 入口; 旧 `fetch/snapshot/start` 等入口只返回 `legacy_command_removed` JSON 和 replacement; 深度 runtime hook/replay/token trace 能力切到 `jsh`.
