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

- 浏览器是 `~/Applications/Agent Chrome.app` (`com.agentbrowser.testchrome`), 不是系统 Google Chrome.
- 窗口默认可见. 日常开页和点击不激活应用, 不切换前台标签. 只有用户要求接手时才用 chrome-show. 仅用户点名时隐藏. macOS 先启动进程, 首次 go 直接打开目标, 用 instance-list 和 --label 识别. 每组点击或按键只在目标的同一 CDP 连接上临时模拟页面焦点.
- 默认代理 `http://127.0.0.1:7890`. 禁止 `18701`.
- facade 默认走 shim **19222**, Chrome CDP **19221**. `--label managed` 直连 19221.
- `--label <instance>` 走该实例 CDP; 未运行则硬失败, 不掉进 live-bridge / 主 Chrome.
- `--label son|union` 才是用户主 Chrome live-bridge, 仅用户点名.
- Chrome 142+ 忽略 `--load-extension`. 用 `--enable-unsafe-extension-debugging` + CDP `Extensions.loadUnpacked`. 全失败会杀该口 Chrome; 杀不掉则记 unhealthy, 下次不得把裸 Chrome 当成 `existing`.
- 多实例: `instance-up --name us --proxy http://127.0.0.1:7890`, 然后 `go <url> --label us`.

## 浏览器隔离与路径

- 用户主 Chrome (son/union/Default) 不被默认控制, 也不装 AB 扩展.
- Darwin managed profile: `~/Library/Application Support/agent-browser-cli/CodexChrome`.
- Darwin 实例 profile: `~/Library/Application Support/agent-browser-cli/instances/<name>`.
- 扩展同步到 `~/.local/share/agent-browser-cli/managed-extension` (只 patch dest, 不改源树).
- Windows 路径契约只适用于非 Darwin 分支.

## Agent 主路径

普通导航复用本会话主页, 新开页面才加 --new-tab. 用 go 返回的 data.targetId 固定后续 look 和 do 的 --tab. go 和 look 的默认引用省略值为 null 的可选属性, 保留 false, 0 和空字符串. 执行动作前先核对最新引用. 不跨实例或会话猜测页面.

普通页面点击前检查可见性, 禁用状态和中心点遮挡. 目标失效时重新 look, 不按相邻元素位置补点.

等待失败时读取 failure.stage 与 data.do 或 data.result. 已执行或回执不明时先只读核对, 不自动重放写操作. close-tab 要求浏览器确认页面消失并成功释放租约. 部分清理失败时保留未完成项.

schema 从解析器列出公开命令, self-test 做离线自检, bridge-health 才检查运行态. 帮助和命令发现不创建会话.

## 成功标准

- `bridge-health.ok=true`.
- Darwin 进程二进制是 `Agent Chrome.app`, 不是 `/Applications/Google Chrome.app`.
- `--label us` 的 go/look 打到实例 port (>=19231), 默认 go 打 managed 19222/19221.
- 实例未运行时 `go --label us` 为 `instance_not_running` 或 `unknown_label`, 主 Chrome 无新导航.
- `Extensions.loadUnpacked` 全失败时启动 `ok=false`; leftover Chrome 不得在后续 `ensure_bridge` 里变成 `existing`.
