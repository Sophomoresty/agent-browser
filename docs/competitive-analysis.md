# Agent Browser 竞品定位

## 结论

Agent Browser 的核心价值是可验证的用户 Chrome 边界和完整生命周期, 不是追求所有场景的单次命令最低延迟. 运行时已经采用本地常驻 daemon, 缩小了与专用 daemon CLI 的启动差距.

## 本机测量

以下数据来自同一台 macOS, 同一套 Chrome for Testing 161, 同一个回环表单和相同的六步流程. 计时排除浏览器启动和首次连接, 只用于本机回归, 不代表跨设备基准.

| 工具 | 版本 | 六步热身中位数 | 主要定位 |
| --- | --- | ---: | --- |
| Agent Browser | 2.0.0, 常驻 runtime | 约 281 ms | 托管 Chrome, 用户 Chrome, 租约和 Agent 接入 |
| Vercel agent-browser | 0.45.1 | 约 140 ms | 通用 Chromium 操作和后台 daemon |
| Playwright CLI | 0.1.27 | 约 1867 ms | 回放, 断言和复杂测试流程 |

Vercel agent-browser 的常驻 daemon 是值得采用的架构参考. Agent Browser 已加入按 session 隔离的本地 Unix socket, 空闲 60 秒退出, 进程和 Chrome 生命周期分别回收. 速度差距不能作为用户 Chrome 安全边界的替代指标.

## Agent Browser 的优势

1. 用户 Chrome 和托管 Chrome 是显式两条路由. `--user` 不会隐式启动另一个浏览器, 也不会把个人标签转移到托管环境.
2. 用户 Chrome 要求精确 profile, tab 和 session. 租约, stale ref, URL 变化和不明回执都有失败状态, Agent 不会自动猜测或重放写操作.
3. 托管 Chrome 有独立 profile, 代理, CDP 端口和回收器. 租约释放后空闲退出, 用户主 Chrome 不在回收范围.
4. CLI, skill, stdio MCP 和 Native Messaging 扩展使用同一套 Agent Browser 语义. `agent-browser setup` 和 `br mcp` 把接入步骤压缩到固定入口.
5. 输出保持单行 JSON envelope, 失败阶段和恢复命令机器可读, 适合 Codex, Claude Code 和自建 Agent runner.

## 需要承认的边界

- Vercel agent-browser 在通用独立页面短测中更快. 如果只需要 Chromium 的快速短命令, 它是更直接的选择.
- Playwright CLI 在测试回放和断言生态上更成熟. Agent Browser 保留直接 CDP 和测试脚本能力, 没有试图替代完整测试框架.
- Agent Browser 的用户 Chrome扩展首次仍需要用户在 `chrome://extensions` 加载. 这是 Chrome 的安装安全限制, 安装器只负责宿主注册和路径准备.
