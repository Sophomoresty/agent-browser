# Agent Browser

[![CI](https://github.com/Sophomoresty/agent-browser/actions/workflows/ci.yml/badge.svg)](https://github.com/Sophomoresty/agent-browser/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Agent Browser 是面向 coding agent 的本地浏览器自动化运行时. 它把托管 Chrome 和用户主 Chrome 放在同一套命令, JSON, MCP 和生命周期契约下.

- 正式命令是 `agent-browser`
- `br` 是短命令别名
- `agent-browser-cli` 是兼容入口
- 默认输出是 `ab.envelope.v1` 单行 JSON
- 用户主 Chrome 永远由用户管理, Agent Browser 只通过扩展和租约访问
- 托管 Chrome 和本地 runtime 都会在空闲后自动退出

项目仓库是 [github.com/Sophomoresty/agent-browser](https://github.com/Sophomoresty/agent-browser). `br` 不是产品名称, 只是为了让 Agent 的日常调用更短.

## 安装和接入

```bash
uv tool install 'git+https://github.com/Sophomoresty/agent-browser.git'
agent-browser setup
```

`setup` 会安装 Agent Browser 用户 Chrome 扩展, 本地 Native Messaging 宿主和 MCP 启动器. Chrome 出于安全限制不允许 Native Messaging 宿主静默安装扩展, 首次安装后需要在 `chrome://extensions` 手动加载 `~/.agent-browser/extension`, 然后重新打开扩展. 命令输出中的 `reloadRequired` 是唯一需要人工确认的步骤.

Agent 可以直接调用 `br` 或 `agent-browser`:

```bash
br --user doctor
br --user tabs --profile "$PROFILE"
br --user go https://example.com --profile "$PROFILE" --new-tab
```

需要 MCP 时, 在 Agent 配置中使用 `br mcp`. 该入口使用本机用户 Chrome 桥接, 不需要手写 Python 路径或环境变量.

## Agent 工具接入

Agent Browser 同时支持 Cursor, Codex, Claude Code 和其他支持本地命令或 stdio MCP 的 Agent 工具.

| Agent 工具 | 推荐入口 | 适用场景 |
| --- | --- | --- |
| Cursor | `br mcp` | MCP 工具调用和项目内浏览器任务 |
| Codex | `br mcp` 或 `br schema` | MCP 调用, 脚本编排和机器可读命令发现 |
| Claude Code | `br mcp` | MCP 工具调用和长期会话中的页面租约 |
| 其他 Agent | `agent-browser ...` | 直接调用单行 JSON CLI |

MCP 配置只需要把命令设置为 `br`, 参数设置为 `mcp`. 如果 Agent 工具不支持 MCP, 直接执行 `br schema` 获取命令和参数契约.

```json
{
  "command": "br",
  "args": ["mcp"]
}
```

具体配置文件位置由 Cursor, Codex 或 Claude Code 自己管理. 仓库不要求手写 Python 路径, 虚拟环境路径或代理变量.

## 固定入口

```bash
br doctor
br bridge-health
br schema
br schema do
```

## Darwin 契约

- 默认使用 `~/Applications/Agent Chrome.app` (`com.agentbrowser.testchrome`). `doctor`, `self-test`, `bridge-health`, `instance-list`, `proxy get` 仅观察. 需要启动托管浏览器时用 `br bridge-up`. 托管操作通过 CDP 直接请求目标.
- 窗口默认可见. 日常开页和点击不激活应用, 不切换前台标签. 只有用户要求接手时才用 chrome-show. 仅用户点名时隐藏. macOS 先启动进程, 首次 go 直接打开目标, 用 instance-list 和 --label 识别. 每组点击或按键只在目标的同一 CDP 连接上临时模拟页面焦点.
- 默认代理 `http://127.0.0.1:7890`. 禁止 `18701`.
- facade 默认走 shim **19222**, Chrome CDP **19221**. `--label managed` 直连 19221.
- `--label <instance>` 使用指定实例的 CDP, 未运行则停止. `bridge-up` 默认只启动托管环境, `--live-port PORT` 显式启用旧扩展服务.
- Chrome 142+ 忽略 `--load-extension`. 用 `--enable-unsafe-extension-debugging` + CDP `Extensions.loadUnpacked`. 全失败会杀该口 Chrome; 杀不掉则记 unhealthy, 下次不得把裸 Chrome 当成 `existing`.
- 已知目标链接用 `go <url> --new-tab` 后台创建. 可见 Chrome 中网页自己发起的弹窗仍可能置前. 全程无窗口任务显式选用独立 `instance-up --name quiet --headless`, 后续带 `--label quiet`, 不继承日常登录态.

## 浏览器隔离与路径

- 用户主 Chrome 的配置和生命周期由用户管理. 只使用 Agent Browser 扩展. 不向个人配置安装托管扩展.
- Darwin managed profile: `~/Library/Application Support/agent-browser-cli/CodexChrome`.
- Darwin 实例 profile: `~/Library/Application Support/agent-browser-cli/instances/<name>`.
- 扩展同步到 `~/.local/share/agent-browser-cli/managed-extension` (只 patch dest, 不改源树).
- Windows 路径契约只适用于非 Darwin 分支.

## 用户主 Chrome

1. 用 `br doctor --user` 找到 connected=true 且 paused=false 的目标配置. 多个可用配置要求精确 ID 或唯一名称. 用 `br tabs --user --profile "$P"` 核对原标签 ID, URL 和活动状态.
2. 已有页执行 `br go "$URL" --user --profile "$P" --tab "$T"`. 仅当明确指定的目标页 active=true 时加 `--active`. 修改已打开的原页地址另需 `--allow-user-navigation`. 用户指定新页时使用 `--new-tab`. 省略标签时只复用本会话唯一的同址租约, 无匹配则新建, 匹配多个则停止.
3. 按 `br schema do` 的 `data.user` 使用本后端支持的选项. `look`, `do`, `eval`, 同源 `fetch`, `screenshot` 和只读 `browser-cdp-command` 都用同一 `--user --profile "$P" --tab "$T"`. 主 Chrome 的正文快照和动作会清空原引用. 点击和填写后重新取引用, 检查实际结果. 新窗口用 `data.openedTab.targetId` 另行核验.
4. `br release --user --profile "$P" --tab "$T"` 归还原标签. 仅本会话新建的空闲页可加 `--close-created`. 复核 `data.verified` 或 `alreadyReleased`, 以及 `tabs` 的 `owned`. 主 Chrome 归还前禁止销毁整个会话.

保持同一个 `--session-id` 或自动派生的任务身份. 通过 `~/.agent-browser/runtime/client.py` 使用 Agent Browser v3 的本地消息代理. 任务租约和引用保存在 SQLite 的 session_state, 按会话、配置、标签隔离. URL 改变, 页面停用或回执不明时以原会话核对 `tabs`, 不重复提交. `web` 兼容命令使用同一后端, 不读取旧的全局状态.

## Agent 主路径

- 按任务选择范围. 同一登录态复用主页, 并排开页加 `--new-tab`. `go <url> --limit 20` 限制首屏引用数.
- 同一进程中的临时独立登录用 `go <url> --context new`. 保存 `data.contextId`, 续用 `--context ID`, 同组加页用 `--context ID --new-tab`. 回共享主页用 `--context default`. 独立持久账号或独立进程配置才开命名实例.
- 所有操作固定会话和路由, 用 `data.targetId` 指定 `--tab ID`. `tabs` 只读列出本会话上下文和剩余时间. 资源已失效时重新核验, 避免隐式回退到共享页.
- 结束用 `session close-context ID`. 最后一个页面关闭或空闲 1800 秒后自动释放. 创建时可用 `--context-ttl` 指定 1 到 86400 秒. 普通托管标签的默认租约也是 1800 秒. 所有租约释放后, agent Chrome 默认再空闲 60 秒自动退出. 可用 `AB_MANAGED_IDLE_SHUTDOWN=秒` 调整, 设为 `0` 表示立即退出. 个人 Chrome (`--user`) 永不由此回收.
- 下载绑定 `task download URL --tab ID --output FILE`, 检查文件长度和摘要. 显式选择的页面决定登录态.

## 运行时生命周期

- 常用命令由每个 `--session-id` 对应的本地 Unix socket 常驻进程复用 Python 控制面, 默认空闲 60 秒后退出. 这减少重复启动解释器和 CDP 连接的开销.
- `AB_RUNTIME_IDLE_SHUTDOWN=秒` 调整空闲退出时间, `AB_RUNTIME_IDLE_SHUTDOWN=0` 表示立即退出. `AB_DISABLE_RUNTIME=1` 只用于排障, 会恢复逐命令进程模式.
- Agent Chrome 的 Chrome 进程仍由独立租约回收器管理. 所有租约释放后默认再等待 60 秒退出, 用户主 Chrome 永远不会被这个回收器关闭.

## 聚焦观察与动作

- `br look --tab "$T" -s '#form' --limit 20` 仅读唯一匹配区域, 含根节点. 未命中, 多个匹配或 CSS 无效时失败. 缺省最多 80 个交互引用. `truncated` 表示结果有截断.
- 重复同一观察加 `--diff`. `mode=diff` 时 `refs` 是新增或变化的行, `removed` 是离开当前视图的编号. 首次, 切换目标, 文档, URL, 选区或上限时 `mode=full` 并返回 `reset`. 本地保留当前完整视图.
- `--text` 读取可见文本, 默认 4000 字符. `--simplified` 读取精简 HTML, 默认 12000 字符. 可配 `-s` 和 `--limit`, 均保留既有交互引用. `--a11y` 的 `@aN` 只用于结构诊断, 动作前重新 `look`.
- `@eN` 绑定当前页面的元素, 可跳号. 控件被替换或关键语义变化时 `stale_ref` 中止. 用同一会话的 `br look --tab "$T"` 复核. 截图的 `annotatedRefs` 只列实际绘制的编号.
- `do --no-monitor` 跳过 DOM 监测. `do --batch` 先验证整批参数, 逐步复核租约和引用. 检查 `data.results` 和零基 `failure.step`. 已执行步骤不回滚. 等待原节点用 `--wait @eN`, 等待新内容用 `--wait CSS`.
- `go` 默认复用主标签. 旧隐藏参数 `--reuse` 已移除. `go` 和 `look` 省略空缺属性, 保留 false, 0 和空字符串. 旧客户端升级后先重读页面.

等待失败时读取 failure.stage 与 data.do 或 data.result. 已执行或回执不明时先只读核对, 不自动重放写操作. close-tab 要求浏览器确认页面消失并成功释放租约. 部分清理失败时保留未完成项.

`br schema` 列公开命令, `br schema <command> [subcommand]` 输出该命令的参数与互斥组. `self-test` 离线自检, `bridge-health` 检查运行态. 帮助和命令发现不创建会话.

## 成功标准

- 隔离验证工具位于 `~/.local/opt/br-qa`, 使用 @playwright/test 1.66.1, @playwright/cli 0.1.27, agent-browser 0.45.1. 对应可见 Chrome for Testing 由 Playwright 安装在 `~/.local/share/browser-binaries/playwright`.
- `node tests/real_user_chrome.cjs` 在两个临时 profile 上验证 Agent Browser 扩展, 独立 Native Messaging 宿主, 代理, 点击, 填写, 新标签, URL 变化, CDP, 截图与归还. 不连接用户配置.
- `node tests/compare_browsers.cjs` 按相同六步流程对比三套 CLI. 计时排除启动与连接, 各六轮取后五轮中位数. 每轮独立断言输出值和提交次数. 仅用于本机回归.
- `make build` 先生成源码包, 再从源码包构建 wheel, 避免混入旧的 `build/lib` 文件.
- `bridge-health.ok=true`. 核对转发端与目标浏览器的标识一致.
- 用 `uv sync --locked --extra dev --extra screenshot` 准备开发环境. 离线用 `.venv/bin/python -m pytest -q`. 在独立测试状态和可用的 managed Chrome 上运行 `AB_E2E=1 .venv/bin/python -m pytest -q tests/test_e2e.py` 验证真实生命周期, 同源隔离和文件内容.
- Darwin 进程二进制是 `Agent Chrome.app`, 不是 `/Applications/Google Chrome.app`.
- `--label us` 的 go/look 打到实例 port (>=19231), 默认 go 打 managed 19222/19221.
- 实例未运行时 `go --label us` 为 `instance_not_running` 或 `unknown_label`, 主 Chrome 无新导航.
- `Extensions.loadUnpacked` 全失败时启动 `ok=false`; leftover Chrome 不得在后续 `ensure_bridge` 里变成 `existing`.

## 竞品定位

本仓库的本机回归不是跨机器性能承诺. 在同一 macOS, 同一回环页面和相同六步流程上, 最近一次结果为 Agent Browser 约 281 ms, Vercel agent-browser 0.45.1 约 140 ms, Playwright CLI 0.1.27 约 1867 ms. Vercel agent-browser 的常驻 daemon 方案是有效参考, Agent Browser 已采用同类本地常驻控制面.

Agent Browser 的差异化能力集中在用户 Chrome 安全边界和生命周期管理. `--user` 路由要求精确 profile, tab 和 session, 通过租约阻止误操作和隐式抢占. 托管 Chrome 与用户 Chrome 分离, 过期租约和空闲托管进程自动回收, stale ref 和不明回执默认停止. 这些能力与通用浏览器自动化速度无关, 是本项目面向 Agent 接入的核心取舍.

## 贡献

欢迎使用 Cursor, Codex, Claude Code 或其他 coding agent 参与贡献. 贡献可以是代码, 测试, 文档, Agent 接入示例, MCP 兼容性修复, 生命周期问题复现或竞品基准.

提交前执行下面的检查.

```bash
uv sync --locked --extra dev
make ci
make build
```

涉及用户主 Chrome 时, 额外执行真实回归. 它只使用临时 profile, 不连接个人 Chrome.

```bash
node tests/real_user_chrome.cjs
python3 "$HOME/.codex/skills/local-cli-contract/scripts/audit_clis.py" "$PWD"
```

提交说明请包含变更范围, 验证命令和已知边界. 不要把本机性能数据写成跨机器承诺, 不要提交 cookies, profile 数据, token, 截图中的个人信息或本地状态文件.

详细流程见 [CONTRIBUTING.md](CONTRIBUTING.md), 开源发布约束见 [docs/open-source.md](docs/open-source.md).

## 许可证

Agent Browser 使用 MIT License. 详见 [LICENSE](LICENSE).
