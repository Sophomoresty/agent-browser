# Agent Browser 竞品定位

## 结论

Agent Browser 可以操作用户指定的现有 Chrome 标签, 也可以单独启动托管浏览器. 前者需要明确选择配置和标签, 后者由工具负责启动和空闲回收.

## 本机测量

在同一台 Mac 上用 Agent Chrome 159.0.8154.113 分别启动独立配置. 每轮打开本地表单, 观察输入框, 填写, 再观察按钮, 点击并读取结果. 每个工具跑 6 轮, 排除首次连接和首轮预热, 取后 5 轮的中位数. 测试还核对了每轮只提交一次. 以下数据只反映本机的这次运行.

| 工具 | 版本 | 六步热身中位数 | 主要定位 |
| --- | --- | ---: | --- |
| Agent Browser | 2.0.0, 常驻 runtime | 248 ms | 托管 Chrome, 用户 Chrome, 租约和 Agent 接入 |
| Vercel agent-browser | 0.45.1 | 132 ms | 通用 Chromium 操作和后台 daemon |
| Playwright CLI | 0.1.27 | 1875 ms | 回放, 断言和复杂测试流程 |

按[贡献指南](../CONTRIBUTING.md#验证)准备独立的 Playwright 目录. 三个工具均连接同一版本的 Agent Chrome, 每个工具使用单独的临时配置. 对照工具仅安装在测试目录, 避免覆盖 Agent Browser 的同名命令.

```bash
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm install --prefix "$BR_QA_ROOT" @playwright/cli@0.1.27 agent-browser@0.45.1
node tests/compare_browsers.cjs
```

## Agent Browser 的优势

1. 用户 Chrome 和托管 Chrome 是显式两条路由. `--user` 不会隐式启动另一个浏览器, 也不会把个人标签转移到托管环境.
2. 用户 Chrome 要求精确 profile, tab 和 session. 租约, stale ref, URL 变化和不明回执都有失败状态, Agent 不会自动猜测或重放写操作.
3. 托管 Chrome 有独立 profile, 代理, CDP 端口和回收器. 租约释放后空闲退出, 用户主 Chrome 不在回收范围.
4. CLI, skill, stdio MCP 和 Native Messaging 扩展使用同一套 Agent Browser 语义. `agent-browser setup` 和 `br mcp` 把接入步骤压缩到固定入口.
5. 输出保持单行 JSON envelope, 失败阶段和恢复命令机器可读, 适合 Codex, Claude Code 和自建 Agent runner.

## 需要承认的边界

- Vercel agent-browser 在通用独立页面短测中更快. 如果只需要 Chromium 的快速短命令, 它是更直接的选择.
- Playwright CLI 在测试回放和断言生态上更成熟. Agent Browser 保留直接 CDP 和测试脚本能力, 没有试图替代完整测试框架.
- 系统 Chrome 首次需要用户在 `chrome://extensions` 加载扩展. 安装器负责宿主注册和路径准备.
