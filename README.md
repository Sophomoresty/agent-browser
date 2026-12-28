# <img src="docs/agent-browser-banner.png" width="100%" alt="Agent Browser, 让 AI 操作你的 Chrome">

[![CI](https://github.com/Sophomoresty/agent-browser/actions/workflows/ci.yml/badge.svg)](https://github.com/Sophomoresty/agent-browser/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Agent Browser 让 coding agent 接着处理你指定的 Chrome 标签页. 你点名哪个标签, 它就在那个标签上继续点击, 填写, 截图, 其余标签不动. 需要干净环境时, 让它另开一个独立 profile 的 Chrome 跑完表单测试, 用完由它回收. 你不用写选择器, 页面命令返回一行 JSON, 元素用 `@eN` 引用, 失败时给出错误类别和恢复命令.

| | 系统 Chrome 已开标签 (`--user`) | 托管 Agent Chrome |
| --- | --- | --- |
| 登录态 | 你的真实 profile | 独立 profile, 从零开始 |
| 谁管理生命周期 | 你, Agent 只借用 | Agent Browser 的租约回收器 |
| 结束方式 | `release` 归还原标签并关闭本会话新建的临时页 | `close-tab` 或空闲回收 |
| 首次准备 | `br setup` 加每个 Chrome 配置首次加载一次扩展 | 无 |

托管 Agent Chrome, 系统 Chrome 扩展模式和免扩展窗口模式共用同一套命令和同一套 `ab.envelope.v1` 单行 JSON 输出. `br mcp` 这个 MCP 入口只服务扩展模式, 托管 Agent Chrome 和免扩展窗口模式都通过 CLI 驱动. 正式命令是 `agent-browser`, `br` 是短命令别名, `agent-browser-cli` 是兼容入口. 免扩展窗口模式 `--native` 只定位和切换窗口标签, 能力范围见路径三.

## 安装

本文档描述 macOS 上的行为. 需要 Python 3.11+, [uv](https://docs.astral.sh/uv/) 和已安装的 Google Chrome. 托管路由另需 Node.js, 首次会 `npm install ws` 到状态目录.

运行下面的命令前, 请先打开安装在 `/Applications/Google Chrome.app` 的系统 Google Chrome. 首次执行时 macOS 可能要你允许终端自动化控制 Chrome.

```bash
uv tool install 'git+https://github.com/Sophomoresty/agent-browser.git' && "$(uv tool dir --bin)/br" setup --native
```

只安装 CLI 时, 单独执行前半段.

```bash
uv tool install 'git+https://github.com/Sophomoresty/agent-browser.git'
```

后半段的 `br setup --native` 是免扩展窗口接入的首次核验, 见路径三.
之前已经从这个 GitHub 仓库用 uv 安装过, 想显式刷新到最新版时可以执行 `uv tool install --reinstall 'git+https://github.com/Sophomoresty/agent-browser.git'`, 需要默认窗口时再执行一次 `br setup --native`. 用源码 editable 安装的用户不要用它覆盖自己的安装.

## 先确认托管 Chrome 的出口代理

托管 Agent Chrome 启动时会带一个出口代理, 默认是 `http://127.0.0.1:7890`. 这个地址上没有代理在跑, 页面就打不开, 所以先确认或者改掉.

```bash
br proxy get
br proxy set http://127.0.0.1:7890
```

第二条命令里的地址换成你自己的代理, 默认值也可以用环境变量 `AB_DEFAULT_PROXY` 改. 改动在托管浏览器下次启动时生效.

## 路径一, 托管 Agent Chrome

不需要额外安装步骤. 第一次执行页面命令时, Agent Browser 会从系统 Google Chrome 复制出独立的 `~/Applications/Agent Chrome.app` 并启动它. 这个窗口默认可见, 用独立 profile 和独立端口, 不向你的个人 Chrome 配置安装任何东西. `br doctor` 和 `br bridge-health` 只观察, 不启动浏览器.

下面几行放在同一个脚本里连着跑, 保持同一个 session, 先取页面 ID 再观察.

```bash
T=$(br go https://example.com --jq .data.targetId)
br look --tab "$T"
br do @e1 click --tab "$T"
br close-tab "$T"
```

- `go` 返回的 `data.refs` 就是可以直接动作的元素引用, `--jq .data.targetId` 只取页面 ID, 存进 `$T`.
- 上面 `@e1` 只是占位, 换成 `look` 输出里实际看到的那个链接的 ref 再点.
- `@eN` 只对最近一次观察有效. 页面变了先 `look` 再 `do`, 不要假设 `@e1` 还是同一个链接.
- 每条页面命令都带 `--tab "$T"`, 动作就不会落到别的标签上, 做完用 `close-tab` 关掉自己开的页面.

## 路径二, 系统 Chrome 里已有的标签 (扩展模式)

同一台 Mac 只需要安装一次本机桥接. 扩展要在每个 Chrome 配置里各自首次加载一次, 加载过的配置不用重做. 当前扩展版本是 3.2.1. 已经装过旧版的, 先执行 `br setup` 更新本机扩展文件, 再在每个要用到的 Chrome 配置里重新加载一次扩展, `br doctor --user` 可以看到每个配置当前加载的版本.

已经装过就先看状态, 这条命令只观察, 不会启动任何浏览器.

```bash
br doctor --user
```

`doctor --user` 是已登记身份的快照. `data.registered` 是登记过的 profile 数, 里面可能有旧的离线记录. `data.ready` 是当前可用的 profile 数. 有一条在线时其余配置可能还没接入, 每个配置都要单独确认.

只有首次使用, 或者失败里出现 `bridge_missing` 时, 才需要装桥接.

```bash
br setup
```

`setup` 把扩展装到 `~/.agent-browser/extension`, 注册本地 Native Messaging 宿主 `com.agentbrowser.user_chrome`, 并写好 MCP 启动器. 重复执行是幂等的. 返回的 `changed` 和 `reloadRequired` 只说明本机文件有没有变化, 不证明某个 profile 已经在线.

macOS 上用下面这条命令核对已打开的普通窗口.

```bash
br doctor --user --windows
```

它通过 Apple Events 只核对已打开的普通窗口, 无法核实时返回非零. `data.windows[].windowId` 和 `profileId` 的对应关系用来选 `--profile`. 窗口数和 profile 数各自独立, 一个配置可以开多个窗口.

每个要接入的配置先开一个普通 HTTP(S) 页面. 你确认之后, 再让 Agent 执行下面两条命令里的一条.

```bash
br setup --connect all
br setup --connect WINDOW_ID
```

不带 `--desktop` 时, `--connect` 会跳过已经连上的窗口, 在待接入的窗口里打开或复用 `chrome://extensions/`, 并用 Finder 选中本机扩展目录. 后面还有需要你操作的地方时, 命令返回非零, 不宣称成功. Chrome 不允许静默安装扩展, 加载这一步要有人在界面上完成. 未打开的配置不会被切换, 需要先打开对应窗口.

1. 在扩展页开启开发者模式.
2. 把 Finder 里选中的 extension 目录拖进扩展页, 或者用加载已解压的扩展程序选它.
3. 重新跑 `br doctor --user --windows`, 明确选对应的 `profileId`.

由 agent 完成界面操作时加 `--desktop`. 它每次只定位一个未接入的普通窗口, 保持 Chrome 在前台, 不调 Finder.

```bash
br setup --connect WINDOW_ID --desktop
br setup --connect all --desktop
```

需要界面操作时命令返回非零 `desktop_action_required`, `data.desktop` 给出目标窗口, 标签和随包的桌面操作脚本. agent 凭授权的原生桌面控制打开 Chrome 开发者模式, 用加载未打包的扩展程序在目录选择器里核对固定的 Agent Browser 扩展目录后提交, 再用下面两条命令验证.

```bash
br doctor --user --windows
br tabs --user --profile "$P"
```

验证通过后, 再按授权对剩余目标重复同一流程. 终端本身不代替宿主的原生桌面能力, 也不静默绕过 Chrome 的权限.

然后按固定顺序借标签, 观察, 动作, 归还.

```bash
br tabs --user --profile "$P"
br go "$URL" --user --profile "$P" --task '查物流' --tab "$T"
br look --user --profile "$P" --tab "$T"
br do @e1 click --user --profile "$P" --tab "$T"
br release --user --profile "$P" --tab "$T"
```

- 只有一条可用 profile 时, 后续命令可以省略 `--profile`. `doctor --user` 在有多条可用 profile 时仍然成功, 这时 `data.profileRequired` 是 `true`, `data.profiles[]` 列出全部, 取 `connected=true` 且 `paused=false` 的那一行的 id 或唯一 name. 有多条时必须写 `--profile`, 否则命令以 `profile_required` 停止.
- `--tab` 取 `data.tabs[].targetId`, 和 `tabId` 同值. `go` 里的 `$URL` 要和标签当前地址一致, 要改已打开标签的地址必须同时加 `--allow-user-navigation`. 目标标签 `active=true` 时 `go` 必须同时加 `--active`, 它只在该标签确实是 active 时才被接受.
- `@eN` 同样只对最近一次 `look` 有效, 不要盲点.
- `--task` 给这一组页面起任务名, Agent 按你的目标自己拟一个简短的名称传进来, 不用你每次起名. 名称最多 32 个字符, 不要写账号, 订单号这类敏感信息. 用 MCP 时对应 `browser_open.taskName`.
- 带任务名的页面在标签栏显示 `查物流 · AB`, Agent 正在操作时前面多一个 `●`.
- 同一个窗口里, 同一个会话的同一个任务名会并成一组, 从这些页面点开的子页跟着继承同一个任务名.
- 没有传任务名的旧调用沿用当前唯一在用任务的名称, 没有在用任务时用站点名.
- 分组只加在 Agent 自己接手的页面上, 不改你已有的分组和固定页面, 也不改变 `release` 的会话作用域.
- `release` 默认把借用的标签原样还给你, 页面上已经点过或填过的地方不会撤销, 同时关闭本会话新建且没有被用到的安全后台临时页.
- 加 `--keep` 时保留本会话新建的页面, 并解除对它们的控制.
- `--close-created` 是原有的严格单页关闭参数, 只关 `--tab` 指定的这一页.
- `br release --user --profile "$P" --all` 一次收尾本会话在这个配置里的全部页面, 其他会话和其他配置不受影响.
- `--all` 不会因为一页还在等提交就阻塞同一批其他可归还页. 部分失败时命令非零且 `ok=false`, `failure.error_class` 是 `release_partial`, `data.releasedIds` 和 `data.closedIds` 是已核对的成功部分, `data.failures[]` 每项带 `tabId` 和 `code` (例如 `NAVIGATION_PENDING`), `data.remainingIds` 是核实后仍在本会话控制中的标签. 再次收尾前先用原会话和配置的 `tabs` 对账, 不重复提交, 不盲目重放, 也不强关未完成的提交. MCP 的 `browser_release` 部分失败时 `isError=true`, 并给出同样的部分回执.

`--user` 只操作你点名的那个标签. 没有租约就停, 标签被别的会话占用就停, URL 变了就停, 回执不明就停. 它不会退回托管浏览器, 也不会猜另一个标签. 这条路上的动作只有 `@eN click` 和 `@eN fill`, 观察是交互引用和 `look --text`, 另有 `screenshot`, `eval`, 同源 `fetch` 和一组只读 CDP 方法. 每个命令在这条路上支持的选项见 `br schema <command>` 的 `data.user`.

任务中断, 没来得及 `release` 时, 扩展在约 10 分钟没有操作后按分钟检查, 按同一套规则回收. 这期间你主动切到过的页面, 以及固定页面和正在播放音频的页面等受保护页面都会保留. 回收只作用于扩展路由, 不会关闭你的 Chrome 进程, 也不会清理不属于任何会话的历史标签, `--native` 前台接手不受这些规则影响. 不保证每种客户端都能检测到任务结束, 所以任务正常结束时仍然要主动 `release`.

## 路径三, 系统 Chrome 免扩展窗口 (`--native`)

macOS 上不装扩展也能定位系统 Google Chrome 的窗口和标签. 这条路只做定位和切换, 不安装扩展, 不开调试端口, 不装后台助手.

`br setup --native` 用 `--profile-directory=Default` 打开一次本机回环核验页, 定位名为 `Default` 的初始配置目录, 所以首次核验可能把窗口切到 Default. 这里的 `Default` 是 Chrome 的目录名, 和最近使用的配置, 界面上显示的名称都无关. 核验成功后它清理这个临时的本机核验页, 返回 `data.defaultWindowId`.

同一个 Chrome 进程里, 已核验的那个窗口还存在时, 重复执行会直接复用它. 关掉那个窗口或重启 Chrome 之后窗口号失效, 需要重新执行 `br setup --native` 定位.

```bash
br doctor --user --native
```

它在已打开的 Google Chrome 里列举普通窗口, 窗口号在 `data.windows[].windowId`. 已核验的窗口仍然有效时, 它的 `data.defaultWindowId` 给出那个窗口号. 换了新配置就先打开一个普通窗口再重新查询. 一个配置可以有多个窗口, 窗口号不是 profile ID, 不要用它猜账号.

```bash
br tabs --user --native --window "$W"
br go "$URL" --user --native --window "$W" --tab "$T" --active
br go "$URL" --user --native --window "$W" --new-tab
```

- `tabs` 列出指定窗口里的 HTTP(S) 标签, 取 `data.tabs[].tabId` 和 `url`.
- 带 `--tab "$T" --active` 的 `go` 只核对 `$URL` 和该标签当前地址精确一致, 然后把它切到前台, 不改地址.
- 带 `--new-tab` 的 `go` 在指定窗口里显式新开一个网页.
- 带 `--new-tab` 的 `go` 识别到唯一新增标签但地址出现意外变化时, 操作停止, 不自动跟随. 这时可以用返回里的 `data.tabId` 和 `failure.recovery.command` 在原窗口做只读核对, 不要重复开页. 不是每次失败都带 `tabId`, 后续的页面跳转也不保证都能捕获.

查看, 点击, 填写由已获授权的宿主桌面工具在前台核对完成. 免扩展 CLI 自身没有 DOM, 脚本, 后台点击, 租约或 MCP. 扩展模式单独使用, 这条路的命令不要和 `--profile` 混用.

## 接入 Agent 工具

Cursor, Codex, Claude Code 以及其他支持本地 stdio MCP 的工具都用同一个入口.

```json
{
  "command": "br",
  "args": ["mcp"]
}
```

`br mcp` 暴露的是用户 Chrome 桥接的 `browser_*` 工具, 走的是扩展模式的 `--user`. 托管 Agent Chrome 和 `--native` 都不在 MCP 里. `browser_open` 的 `taskName` 给页面起任务名, 分组规则和 CLI 的 `--task` 相同. `browser_release` 默认按同一套规则回收, 传 `closeCreated: false` 保留本会话新建的页面. 不支持 MCP 的工具直接执行 `br schema` 拿命令和参数契约, 或者直接跑 CLI. 配置里不需要写 Python 路径, 虚拟环境路径或 session socket.

## 输出和失败

默认每条命令输出一行 JSON, 字段固定.

```json
{"ok":true,"schema":"ab.envelope.v1","phase":"go","summary":"page loaded","data":{}}
```

失败时带 `failure`, 里面有错误类别, 多数还带一条可以直接执行的恢复命令. 退出码 `0` 成功, `1` 命令失败, `2` 参数或路由错误. `error_class` 是 `runtime_unconfirmed` 时 `replay` 是 `false`, 命令可能已经执行过, 先用只读命令核对目标和效果, 不要重放写操作.

## 隔离和空闲退出

- **会话身份**. 每个 `--session-id` 是一个独立会话, 引用, 事件和租约按会话隔离. 不传时从 Agent 工具的环境变量或父进程自动派生, 所以 Codex 和 Claude Code 各自拿到自己的会话.
- **引用会过期**. 控件被替换或语义变化时动作以 `stale_ref` 中止, 用同一会话的 `br look --tab ID` 重新取.
- **临时隔离**. `go URL --context new` 建一次性存储, 保存 `data.contextId`, 之后用 `--context ID` 续用.
- **持久隔离**. 需要独立账号或独立进程配置时开命名实例 `br instance-up --name N`, 之后所有命令带 `--label NAME`. 实例未运行时命令直接失败, 不会退回托管浏览器.
- **本地命令运行时**. 每个会话一个常驻进程, 默认空闲 60 秒退出. `AB_RUNTIME_IDLE_SHUTDOWN=秒` 调整, 设为 `0` 关闭空闲退出.
- **托管 Chrome 的空闲退出**. 主托管 Chrome 和 macOS 命名实例都在最后一份租约释放后默认空闲 60 秒退出, `AB_MANAGED_IDLE_SHUTDOWN=秒` 调整, 设为 `0` 表示立即退出. 租约不是任务结束的信号, 任务终止后不保证总在 60 秒内退出.
- **页面租约**. 普通页面租约默认闲置 1800 秒. 活跃或保护中的租约, 在用的临时上下文, 进行中的页面命令都不会被自动打断.
- **命名实例的保留条件**. 实例里还有未归属的手动网页时, 它不会自动退出.
- **profile 目录**. 实例进程停掉后独立 profile 目录保留, 同名再启动可以继续用.
- **`instance-list` 的 `tabs`**. 只计网页, 不算扩展后台页.

任务结束时主动关闭本任务打开的页面和临时上下文. 对本任务创建且确认没有其他使用者的命名实例, 用 `br instance-down --name NAME` 停掉, 再用 `br instance-list` 复核.

本地命令运行时和托管 Chrome 各自独立回收, 用户主 Chrome 的进程永远不在回收范围内; 扩展模式只回收本会话新建的临时页, 见路径二. 全部命令和参数用 `br schema` 查, `br schema <command>` 给出该命令的参数和互斥组, 查的过程不创建会话.

## 贡献

欢迎用 Cursor, Codex, Claude Code 或其他 coding agent 参与. 贡献可以是代码, 测试, 文档, Agent 接入示例, MCP 兼容性修复或生命周期问题复现.

```bash
uv sync --locked --extra dev
make ci      # ruff + pyright + 单元测试
make build   # 先出 sdist, 再从 sdist 构建 wheel
```

涉及用户主 Chrome, 扩展, Native Messaging 或 MCP 时, 额外跑 `node tests/real_user_chrome.cjs`. macOS 实机扩展回归只用 Agent Chrome. 首次运行时, Agent Browser 会从系统 Google Chrome 准备这个应用. 测试用三个互相隔离的临时可见 profile 验证加载, 断开和重连, 不连接个人浏览器, 也不用日常的 Agent Chrome 配置. Playwright 只做驱动, 不安装它自带的浏览器. 加 `--idle` 会实测 10 分钟闲置后的清理, 测试结束清理它创建的测试对象. 提交说明写清变更范围, 跑过的验证命令和已知边界. 不要把本机性能数据写成跨机器承诺, 不要提交 cookies, profile 数据, token, 截图里的个人信息或本地状态文件.

`tests/compare_browsers.cjs` 在同一台机器上用 Agent Chrome 对同一套六步流程做对比, 需要另外装好 Playwright 和被比较的 CLI, Playwright 同样只做驱动, 结果只用于本机回归, 说明见 [docs/competitive-analysis.md](docs/competitive-analysis.md). 详细流程见 [CONTRIBUTING.md](CONTRIBUTING.md), 发布约束见 [docs/open-source.md](docs/open-source.md).

## 许可证

MIT License. 详见 [LICENSE](LICENSE).
