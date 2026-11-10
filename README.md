# agent-browser-cli

Agent-facing managed Chrome CLI. 默认输出 `ab.envelope.v1` JSON, 人类说明不是主入口.

这台 Darwin 上的 PATH 入口是 `agent-browser-cli` (uv tool editable → 本仓库). 不要跑 `make install-local`, 它会覆盖这个入口.

## 固定入口

```bash
agent-browser-cli bridge-up
agent-browser-cli bridge-health
agent-browser-cli schema
```

## Darwin 契约

- 浏览器是 `~/Applications/AB Test Chrome.app` (`com.agentbrowser.testchrome`), 不是系统 Google Chrome.
- 默认后台, 不抢焦点. 用户要看才 `chrome-show`; 看完 `chrome-hide`. 无 `--label` 的 show/hide 只动 managed 进程 pid, 不把 instance 窗一起拉出来.
- 默认代理 `http://127.0.0.1:7890`. 禁止 `18701`.
- facade 默认走 shim **19222**, Chrome CDP **19221**. `--label managed` 直连 19221.
- `--label <instance>` 走该实例 CDP; 未运行则硬失败, 不掉进 live-bridge / 主 Chrome.
- `--label son|union` 才是用户主 Chrome live-bridge, 仅用户点名.
- `cookie-setup` 默认 `cookie_setup_main_chrome_disabled`. Darwin `cookie-sync` sqlite 不可用, 需要 live-bridge 才同步.
- Chrome 142+ 忽略 `--load-extension`. 用 `--enable-unsafe-extension-debugging` + CDP `Extensions.loadUnpacked`. 全失败会杀该口 Chrome; 杀不掉则记 unhealthy, 下次不得把裸 Chrome 当成 `existing`.
- 多实例: `instance-up --name us --proxy http://127.0.0.1:7890`, 然后 `go <url> --label us`.

## 浏览器隔离与路径

- 用户主 Chrome (son/union/Default) 不被默认控制, 也不装 AB 扩展.
- Darwin managed profile: `~/Library/Application Support/agent-browser-cli/CodexChrome`.
- Darwin 实例 profile: `~/Library/Application Support/agent-browser-cli/instances/<name>`.
- 扩展同步到 `~/.local/share/agent-browser-cli/managed-extension` (只 patch dest, 不改源树).
- Windows 路径契约只适用于非 Darwin 分支.

## Agent 主路径

```bash
agent-browser-cli bridge-up
agent-browser-cli bridge-health
agent-browser-cli go https://example.com
agent-browser-cli look
agent-browser-cli do @e1 click
agent-browser-cli eval 'location.href'
agent-browser-cli instance-up --name us --proxy 'http://127.0.0.1:7890'
agent-browser-cli go https://example.com --label us
agent-browser-cli chrome-show --label us
agent-browser-cli chrome-hide --label us
agent-browser-cli instance-list
agent-browser-cli instance-down --name us
```

用户主 Chrome 登录页仅在用户点名时: `look --label son`. Darwin 不要跑 `cookie-setup`.

## 成功标准

- `bridge-health.ok=true`.
- Darwin 进程二进制是 `AB Test Chrome.app`, 不是 `/Applications/Google Chrome.app`.
- `--label us` 的 go/look 打到实例 port (>=19231), 默认 go 打 managed 19222/19221.
- 实例未运行时 `go --label us` 为 `instance_not_running` 或 `unknown_label`, 主 Chrome 无新导航.
- `cookie-setup ` 在 Darwin 上 `cookie_setup_main_chrome_disabled`.
- `Extensions.loadUnpacked` 全失败时启动 `ok=false`; leftover Chrome 不得在后续 `ensure_bridge` 里变成 `existing`.
- `target release` 未命中 lease 时必须 `ok=false`.
