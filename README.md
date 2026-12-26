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
- 已知目标链接用 `go <url> --new-tab` 后台创建. 可见 Chrome 中网页自己发起的弹窗仍可能置前. 全程无窗口任务显式选用独立 `instance-up --name quiet --headless`, 后续带 `--label quiet`, 不继承日常登录态.

## 浏览器隔离与路径

- 用户主 Chrome (son/union/Default) 不被默认控制, 也不装 AB 扩展.
- Darwin managed profile: `~/Library/Application Support/agent-browser-cli/CodexChrome`.
- Darwin 实例 profile: `~/Library/Application Support/agent-browser-cli/instances/<name>`.
- 扩展同步到 `~/.local/share/agent-browser-cli/managed-extension` (只 patch dest, 不改源树).
- Windows 路径契约只适用于非 Darwin 分支.

## Agent 主路径

- 按任务选择范围. 同一登录态复用主页, 并排开页加 `--new-tab`. `go <url> --limit 20` 限制首屏引用数.
- 同一进程中的临时独立登录用 `go <url> --context new`. 保存 `data.contextId`, 续用 `--context ID`, 同组加页用 `--context ID --new-tab`. 回共享主页用 `--context default`. 独立持久账号或独立进程配置才开命名实例.
- 所有操作固定会话和路由, 用 `data.targetId` 指定 `--tab ID`. `tabs` 只读列出本会话上下文和剩余时间. 资源已失效时重新核验, 避免隐式回退到共享页.
- 结束用 `session close-context ID`. 最后一个页面关闭或空闲 1800 秒后自动释放. 创建时可用 `--context-ttl` 指定 1 到 86400 秒. 正在执行的任务受租约保护. 按需启动的本机进程负责保活和回收, 全部释放后退出. 连接中断由 Chrome 的 `disposeOnDetach` 兜底.
- 下载绑定 `task download URL --tab ID --output FILE`, 检查文件长度和摘要. 显式选择的页面决定登录态.

 go 和 look 的默认引用省略值为 null 的可选属性, 保留 false, 0 和空字符串. 执行动作前先核对最新引用. 不跨实例或会话猜测页面.

普通页面点击前检查可见性, 禁用状态和中心点遮挡. 目标失效时重新 look, 不按相邻元素位置补点.

等待失败时读取 failure.stage 与 data.do 或 data.result. 已执行或回执不明时先只读核对, 不自动重放写操作. close-tab 要求浏览器确认页面消失并成功释放租约. 部分清理失败时保留未完成项.

schema 从解析器列出公开命令, self-test 做离线自检, bridge-health 才检查运行态. 帮助和命令发现不创建会话.

## 成功标准

- `bridge-health.ok=true`. 核对转发端与目标浏览器的标识一致.
- 离线用 `.venv/bin/python -m pytest -q`. 在独立测试状态和可用的 managed Chrome 上运行 `AB_E2E=1 .venv/bin/python -m pytest -q tests/test_e2e.py` 验证真实生命周期, 同源隔离和文件内容.
- Darwin 进程二进制是 `Agent Chrome.app`, 不是 `/Applications/Google Chrome.app`.
- `--label us` 的 go/look 打到实例 port (>=19231), 默认 go 打 managed 19222/19221.
- 实例未运行时 `go --label us` 为 `instance_not_running` 或 `unknown_label`, 主 Chrome 无新导航.
- `Extensions.loadUnpacked` 全失败时启动 `ok=false`; leftover Chrome 不得在后续 `ensure_bridge` 里变成 `existing`.
