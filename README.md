# agent-browser-cli

固定入口: `/home/sophomores/.local/bin/agent-browser-cli`.

源码仓库: `/home/sophomores/code/clis/agent-browser-cli`.

底层依赖: `/home/sophomores/.local/opt/agent-browser-mcp-src`.

定位: 复用当前 Windows Chrome 登录态的 CLI-first 浏览器与网站 CLI 化平台. 只做 CLI, 不启用 MCP.

## 安装与验证

```bash
make install-local
command -v agent-browser-cli
agent-browser-cli --json self-test
agent-browser-cli --json audit --offline
agent-browser-cli --json doctor
```

预期入口:

```text
/home/sophomores/.local/bin/agent-browser-cli
```

## 全局输出

- 默认输出 JSON.
- `--json` 是兼容开关, 可放在任意位置.
- `--jq <expr>` 对最终 JSON 使用系统 `jq -c` 过滤.
- 错误默认使用 `status/error/hint/action/reportHint` 结构, 不输出 cookies 或 token.

```bash
agent-browser-cli --json self-test --jq '.passed'
agent-browser-cli --json site list --jq '.count'
```

## 生命周期

```bash
agent-browser-cli start
agent-browser-cli status
agent-browser-cli doctor
agent-browser-cli logs --tail 80
agent-browser-cli wait-tabs --timeout 30
agent-browser-cli extension-path --windows
```

## 标签页与页面读取

```bash
agent-browser-cli tabs
agent-browser-cli switch-tab --url-pattern linux.do
agent-browser-cli open https://example.com
agent-browser-cli open-new-tab https://example.com
agent-browser-cli scan --text-only --maxchars 12000
agent-browser-cli js --file script.js --save-path result.json
agent-browser-cli cdp-command Runtime.evaluate --params-json '{"expression":"document.title"}'
agent-browser-cli cookies --save-path cookies.json
agent-browser-cli screenshot --save-path /absolute/path/page.png
```

## 网站 CLI 化: site adapter

社区 adapter 缓存:

```text
/home/sophomores/.local/share/agent-browser-cli/bb-sites
```

私有 adapter 覆盖目录:

```text
/home/sophomores/.local/share/agent-browser-cli/sites
```

常用命令:

```bash
agent-browser-cli site update
agent-browser-cli site dirs
agent-browser-cli site list
agent-browser-cli site search github
agent-browser-cli site info github/repo
agent-browser-cli site path github/repo
agent-browser-cli site validate github/repo
agent-browser-cli site validate all
agent-browser-cli site github/repo epiral/bb-browser --json
agent-browser-cli site recommend
agent-browser-cli guide
```

Adapter 文件格式兼容 `bb-sites` 的 `/* @meta */` 约定:

```javascript
/* @meta
{
  "name": "platform/command",
  "description": "Search items (fields: title, url)",
  "domain": "www.example.com",
  "args": {"query": {"required": true, "description": "Search query"}},
  "readOnly": true,
  "example": "agent-browser-cli site platform/command hello"
}
*/
async function(args) {
  const resp = await fetch('/api/search?q=' + encodeURIComponent(args.query), {credentials: 'include'});
  if (!resp.ok) return {error: 'HTTP ' + resp.status, hint: 'Login in Chrome first'};
  return await resp.json();
}
```

## Adapter 生产, 验证, 测试

本 CLI 内置 adapter authoring harness, 用来把网站能力稳定沉淀成私有 CLI.

```bash
agent-browser-cli site scaffold mysite/search \
  --domain www.example.com \
  --description 'Search example site' \
  --arg query:true:'Search query'

agent-browser-cli site validate mysite/search
agent-browser-cli site test mysite/search 'hello' --dry-run
agent-browser-cli site mysite/search 'hello' --json
```

约束:

- 私有 adapter 写入 `/home/sophomores/.local/share/agent-browser-cli/sites/<platform>/<command>.js`.
- `site validate` 做静态结构校验, 适合提交前和重构后批量跑.
- `site test --dry-run` 校验参数解析和脚本构造, 不打开浏览器, 不发请求.
- `site test` 不带 `--dry-run` 时才会进入真实 Chrome 页面上下文执行.
- 社区 adapter 的 `args` 兼容 `{name: "description"}` 与 `{name: {required, description}}` 两种格式.
- adapter 函数体兼容 `async function(args) {}`, `export default async function(args) {}`, `module.exports = async function(args) {}`, 以及 `async (args) => ...`.

## 审计闭环

```bash
agent-browser-cli --json audit --offline
agent-browser-cli --json audit
make audit
```

`audit --offline` 不连接真实 Chrome, 只检查 CLI contract, adapter index, adapter validation, README, companion skill, canonical memory. `audit` 会额外检查 daemon 和 tabs.

## 登录态 fetch

在真实 Chrome 页面上下文执行 fetch, 自动携带当前浏览器登录态.

```bash
agent-browser-cli fetch https://www.reddit.com/api/me.json --json
agent-browser-cli fetch /api/me --session-id <sid> --json
agent-browser-cli fetch https://api.example.com/search \
  --method POST \
  --headers-json '{"Content-Type":"application/json"}' \
  --body '{"q":"agent"}'
```

绝对 URL 会自动寻找同域名 tab, 没有时打开 `https://<domain>`. 相对 URL 使用指定或当前 tab.

## 抓包, console, errors, trace

这些命令在页面内安装轻量 instrumentation, 只捕获安装后的 fetch/XHR/console/error/trace 事件.

```bash
agent-browser-cli network clear --session-id <sid>
agent-browser-cli network requests api --with-body --session-id <sid>
agent-browser-cli network route '*analytics*' --abort --session-id <sid>
agent-browser-cli network unroute '*analytics*' --session-id <sid>
agent-browser-cli console --session-id <sid>
agent-browser-cli errors --session-id <sid>
agent-browser-cli trace start --session-id <sid>
agent-browser-cli trace stop --session-id <sid>
```

## Snapshot + @ref 操作

```bash
agent-browser-cli snapshot -i --session-id <sid>
agent-browser-cli click @3 --session-id <sid>
agent-browser-cli fill @5 'hello' --session-id <sid>
agent-browser-cli type @5 ' world' --session-id <sid>
agent-browser-cli select @7 option-value --session-id <sid>
agent-browser-cli check @8 --session-id <sid>
agent-browser-cli get text @3 --session-id <sid>
agent-browser-cli press Enter --session-id <sid>
agent-browser-cli scroll down 800 --session-id <sid>
```

页面导航, AJAX 重绘, 弹窗变化后, 旧 `@ref` 可能失效. 失效时重新运行 `snapshot -i`.

## Discourse / linux.do 抽取

```bash
agent-browser-cli discourse-extract \
  'https://linux.do/t/topic/2036927' \
  --min-likes 6 \
  --download-images \
  --out-dir /home/sophomores/.local/share/codex-cli-artifacts/agent-browser/linuxdo-2036927
```

输出:

- `extracted.json`
- `prompts.jsonl`
- `README.md`
- `post-*/prompt.txt`
- `post-*/source-image-*`
