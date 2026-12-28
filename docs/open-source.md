# Agent Browser 开源计划

## 发布形态

- GitHub 仓库名使用 `agent-browser`.
- Python 包保持 `agent-browser-cli` 作为兼容包名.
- `agent-browser` 是正式命令, `br` 是短命令, `agent-browser-cli` 是旧入口.
- 用户 Chrome 的产品名称, 扩展名称, MCP serverInfo 和安装目录统一使用 Agent Browser.

## 安装契约

```bash
uv tool install 'git+https://github.com/Sophomoresty/agent-browser.git'
agent-browser setup
```

安装器完成四件事. 安装 Agent Browser 扩展到 `~/.agent-browser/extension`, 安装本地 runtime, 注册一个 `com.agentbrowser.user_chrome` Native Messaging 主机, 写入 `start-mcp` 启动器. 重复执行是幂等的, `changed` 和 `reloadRequired` 只说明本机文件有没有变化, 不证明某个 profile 已经在线.

本机桥接在一台 Mac 上只装一次. 扩展要在每个 Chrome 配置里各自首次加载一次, 加载过的配置不用重做. Chrome 不允许静默安装, 加载这一步在 `chrome://extensions` 完成: 由用户在界面上操作, 或由有原生桌面控制能力且获授权的 agent 操作. macOS 上 `br doctor --user --windows` 通过 Apple Events 核对已打开的普通窗口. 用户确认后 `br setup --connect all` 或 `br setup --connect WINDOW_ID` 在待接入窗口打开或复用 `chrome://extensions/` 并用 Finder 选中扩展目录, 仍有用户操作待完成时返回非零. 加 `--desktop` 时改为每次只定位一个未接入的普通窗口, 保持 Chrome 在前台, 不调 Finder, 返回非零 `desktop_action_required`, `data.desktop` 给出目标和随包的桌面操作脚本. agent 打开开发者模式, 用加载未打包的扩展程序在目录选择器核对固定的 Agent Browser 扩展目录, 提交后用 `br doctor --user --windows` 和 `br tabs --user --profile "$P"` 验证, 再按授权逐一处理剩余目标. 终端本身不代替宿主的原生桌面能力, 也不静默绕过 Chrome 权限.

Agent 接入使用下面两个固定入口.

```bash
br --user doctor
br mcp
```

## 兼容和迁移

仅在 `~/.agent-browser` 不存在时从旧目录复制配置, 保留原目录, 跳过运行中的 socket 和锁. 重新安装前备份已有扩展, 运行时和安装记录. Native Messaging 只允许本次安装的扩展连接, 不沿用旧扩展 ID.

## 发布前检查

1. `make ci` 通过 ruff, pyright 和完整单元测试.
2. `node tests/real_user_chrome.cjs` 用三个临时 Agent Chrome 配置验证扩展, Native Messaging, 操作, 截图, 断开重连和归还. 核对 `app="Agent Chrome"`, `leases=0` 和 `cleaned=true`.
3. `node tests/compare_browsers.cjs` 记录同一机器的本地比较数据, 不把单机数据写成普遍性能承诺.
4. `make build` 生成 sdist 和 wheel, 检查扩展图标, 用户 Chrome bundle 和 runtime daemon 都在 wheel 内.
5. GitHub Actions 在 macOS 上运行 `make ci`, 构建发布包并在隔离环境中执行 wheel 的 `br self-test`.
