# Contributing to Agent Browser

感谢参与 Agent Browser. 欢迎通过 Cursor, Codex, Claude Code 或其他 coding agent 提交代码, 测试, 文档和 Agent 接入改进.

## 开发环境

```bash
uv sync --locked --extra dev
```

项目使用 Python 控制面, Chrome 扩展, 本地 runtime daemon, SQLite 状态和 MCP stdio 入口. 正式命令是 `agent-browser`, `br` 是短命令别名.

## Agent 接入

所有支持本地 MCP stdio 的 Agent 工具都使用同一个入口.

```json
{
  "command": "br",
  "args": ["mcp"]
}
```

- Cursor 使用 `br mcp` 作为项目 MCP server.
- Codex 使用 `br mcp` 或直接调用 `br schema` 和其他 JSON CLI 命令.
- Claude Code 使用 `br mcp` 作为本地 stdio MCP server.
- 不支持 MCP 的工具直接执行 `agent-browser` 或 `br`, 每次输出一行 JSON.

Agent 接入不应硬编码 Python 路径, 虚拟环境路径, session socket 或 Chrome profile. 通过 `br schema` 发现命令, 通过 `br doctor` 和 `br bridge-health` 检查状态.

## 修改流程

1. 在当前分支完成最小范围修改.
2. 为行为变化补充回归测试.
3. 保持 `ab.envelope.v1` 单行 JSON 输出和明确退出码.
4. 不把用户主 Chrome 关闭逻辑加入托管回收器.
5. 不提交 cookies, profile 数据, token, 运行时 socket, 截图中的个人信息或本地状态文件.
6. 提交信息保持简洁, 不添加 AI 署名或工具使用痕迹.

## 验证

在仓库根目录检查代码, 构建包并验证全新安装.

```bash
make ci
make build
uvx --isolated --from dist/*.whl br self-test
```

涉及系统 Google Chrome, 扩展, Native Messaging 或 MCP 时, 在 macOS 上用 Agent Chrome 做真实回归. Playwright 只负责驱动. 保留系统 Google Chrome, 由 AB 准备并验证 Agent Chrome 应用.

```bash
export BR_QA_ROOT="$HOME/.local/opt/br-qa"
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm install --prefix "$BR_QA_ROOT" @playwright/test@1.66.1
node tests/real_user_chrome.cjs
```

`real_user_chrome.cjs` 从本次检出的源码执行 `setup`, 通过独立的调试管道在三个临时可见的 Agent Chrome 配置中加载测试扩展. 测试使用独立的 Native Messaging 宿主和本地页面, 不连接个人 Chrome 或日常 Agent Chrome 实例. 核对 `app="Agent Chrome"`, `ok=true`, `profiles=3`, `reconnected=true`, `leases=0` 和 `cleaned=true`.

实测闲置回收时运行 `node tests/real_user_chrome.cjs --idle`. 三配置回归结束后只保留一个临时窗口, 等待超过 10 分钟, 核对 `idleVerified=true`. 应用准备或扩展加载失败时按报错检查环境, 不下载或切换浏览器.

## 性能和竞品数据

本地 benchmark 只用于回归. 测试环境, Chrome 版本, 页面 fixture, 轮次, 预热规则和中位数必须一并记录. 不要把单机结果写成跨机器性能承诺.

## Pull Request

Pull Request 说明应包含.

- 变更目的和影响范围
- 运行过的验证命令
- 兼容性或迁移影响
- 未覆盖的边界
- 如果涉及 Agent 接入, Cursor, Codex 或 Claude Code 的实际配置和结果

README, `docs/` 和命令 schema 属于公开接口. 行为变化时同步更新它们.
