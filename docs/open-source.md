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

安装器完成四件事. 安装 Agent Browser 扩展到 `~/.agent-browser/extension`, 安装本地 runtime, 注册一个 `com.agentbrowser.user_chrome` Native Messaging 主机, 写入 `start-mcp` 启动器.

Chrome 首次加载扩展仍需要用户在 `chrome://extensions` 操作一次. 这是唯一人工步骤, `setup` 的 JSON 返回值通过 `reloadRequired` 明确报告.

Agent 接入使用下面两个固定入口.

```bash
br --user doctor
br mcp
```

## 兼容和迁移

仅在 `~/.agent-browser` 不存在时从旧目录复制配置, 保留原目录, 跳过运行中的 socket 和锁. 重新安装前备份已有扩展, 运行时和安装记录. Native Messaging 只允许本次安装的扩展连接, 不沿用旧扩展 ID.

## 发布前检查

1. `make ci` 通过 ruff, pyright 和完整单元测试.
2. `node tests/real_user_chrome.cjs` 通过两个临时 Chrome profile 的扩展, Native Messaging, 操作, 截图和归还回归.
3. `node tests/compare_browsers.cjs` 记录同一机器的本地比较数据, 不把单机数据写成普遍性能承诺.
4. `make build` 生成 sdist 和 wheel, 检查扩展图标, 用户 Chrome bundle 和 runtime daemon 都在 wheel 内.
5. GitHub Actions 在 macOS 上运行 `make ci`, 构建发布包并在隔离环境中执行 wheel 的 `br self-test`.
