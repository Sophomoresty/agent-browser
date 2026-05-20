from __future__ import annotations

def cmd_network(args: argparse.Namespace) -> int:
    sub = args.network_command or "requests"
    exec_page_script(instrumentation_script(), session_id=args.session_id, timeout=10)
    if sub == "clear":
        result = exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; if (s) s.network=[]; return JSON.stringify({status:'success', cleared:'network'}); })()", session_id=args.session_id)
        return emit(result)
    if sub == "route":
        rule = {"pattern": args.filter or "", "glob": args.filter or "", "abort": bool(args.abort), "body": args.body, "status": args.route_status or 200, "headers": parse_json_object(args.headers_json, label="headers") if args.headers_json else {}}
        script = f"(() => {{ const s=window.__agentBrowserInstrumentation; s.routes.push({json.dumps(rule, ensure_ascii=False)}); return JSON.stringify({{status:'success', routeCount:s.routes.length, rule:{json.dumps(rule, ensure_ascii=False)}}}); }})()"
        return emit(exec_page_script(script, session_id=args.session_id))
    if sub == "unroute":
        pattern = args.filter or ""
        script = f"(() => {{ const s=window.__agentBrowserInstrumentation; const before=s.routes.length; s.routes = {json.dumps(pattern)} ? s.routes.filter(r => r.pattern !== {json.dumps(pattern)} && r.glob !== {json.dumps(pattern)}) : []; return JSON.stringify({{status:'success', removed:before-s.routes.length, routeCount:s.routes.length}}); }})()"
        return emit(exec_page_script(script, session_id=args.session_id))
    script = "(() => JSON.stringify({status:'success', cursor:(window.__agentBrowserInstrumentation?.seq||0), items:(window.__agentBrowserInstrumentation?.network||[])}))()"
    payload = exec_page_script(script, session_id=args.session_id)
    items = filter_events(payload.get("items", []) if isinstance(payload, dict) else [], args)
    if not args.with_body:
        for item in items:
            item.pop("requestBody", None)
            item.pop("responseBody", None)
    return emit({"status": "success", "cursor": payload.get("cursor", 0) if isinstance(payload, dict) else 0, "networkRequests": items, "count": len(items)})

def cmd_console(args: argparse.Namespace) -> int:
    exec_page_script(instrumentation_script(), session_id=args.session_id, timeout=10)
    if args.clear:
        return emit(exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; if (s) s.console=[]; return JSON.stringify({status:'success', cleared:'console'}); })()", session_id=args.session_id))
    payload = exec_page_script("(() => JSON.stringify({status:'success', cursor:(window.__agentBrowserInstrumentation?.seq||0), items:(window.__agentBrowserInstrumentation?.console||[])}))()", session_id=args.session_id)
    items = filter_events(payload.get("items", []) if isinstance(payload, dict) else [], args)
    return emit({"status": "success", "cursor": payload.get("cursor", 0) if isinstance(payload, dict) else 0, "consoleMessages": items, "count": len(items)})

def cmd_errors(args: argparse.Namespace) -> int:
    exec_page_script(instrumentation_script(), session_id=args.session_id, timeout=10)
    if args.clear:
        return emit(exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; if (s) s.errors=[]; return JSON.stringify({status:'success', cleared:'errors'}); })()", session_id=args.session_id))
    payload = exec_page_script("(() => JSON.stringify({status:'success', cursor:(window.__agentBrowserInstrumentation?.seq||0), items:(window.__agentBrowserInstrumentation?.errors||[])}))()", session_id=args.session_id)
    items = filter_events(payload.get("items", []) if isinstance(payload, dict) else [], args)
    return emit({"status": "success", "cursor": payload.get("cursor", 0) if isinstance(payload, dict) else 0, "jsErrors": items, "count": len(items)})

def cmd_trace(args: argparse.Namespace) -> int:
    exec_page_script(instrumentation_script(), session_id=args.session_id, timeout=10)
    if args.trace_command == "start":
        payload = exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; s.trace=[]; s.traceRecording=true; return JSON.stringify({status:'success', recording:true, eventCount:0}); })()", session_id=args.session_id)
    elif args.trace_command == "stop":
        payload = exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; s.traceRecording=false; return JSON.stringify({status:'success', recording:false, traceEvents:s.trace, eventCount:s.trace.length, cursor:s.seq}); })()", session_id=args.session_id)
    else:
        payload = exec_page_script("(() => { const s=window.__agentBrowserInstrumentation; return JSON.stringify({status:'success', recording:!!s.traceRecording, eventCount:s.trace.length, cursor:s.seq, traceEvents:s.trace}); })()", session_id=args.session_id)
    return emit(payload)

def cmd_snapshot(args: argparse.Namespace) -> int:
    result = exec_page_script(snapshot_script(interactive=args.interactive, selector=args.selector or "", max_items=args.max_items), session_id=args.session_id, timeout=args.timeout)
    return emit(result)

def cmd_ref_action(args: argparse.Namespace) -> int:
    action = args.action_name
    if action == "wait":
        target = args.target
        if target and re.fullmatch(r"\d+(\.\d+)?", str(target)):
            time.sleep(float(target) / (1000.0 if float(target) > 50 else 1.0))
            return emit({"status": "success", "action": "wait", "target": target})
        action = "get"
        args.ref = target
        args.attribute = "text"
    if action in {"back", "forward", "refresh", "scroll", "press"}:
        ref = ""
    else:
        ref = args.ref
    script = ref_action_script(
        action,
        ref,
        text=getattr(args, "text", "") or "",
        value=getattr(args, "value", "") or "",
        key=getattr(args, "key", "") or "",
        pixels=int(getattr(args, "pixels", 500) or 500),
        direction=getattr(args, "direction", "down") or "down",
        attribute=getattr(args, "attribute", "text") or "text",
    )
    return emit(exec_page_script(script, session_id=getattr(args, "session_id", None), timeout=getattr(args, "timeout", 15.0)))

def cmd_guide(_: argparse.Namespace) -> int:
    return emit(
        {
            "status": "success",
            "title": "Turn a website into agent-browser-cli site adapter",
            "steps": [
                "Open the target site in Windows Chrome and log in if needed.",
                "Run `agent-browser-cli network requests --with-body` before triggering the target action.",
                "Trigger the page action, then inspect fetch/xhr entries.",
                "Test with `agent-browser-cli fetch` or `agent-browser-cli js --file ...`.",
                f"Write adapter to {LOCAL_SITES_DIR}/<platform>/<command>.js with a /* @meta */ block.",
                "Run `agent-browser-cli site info <platform>/<command>` and `agent-browser-cli site <platform>/<command> ...`.",
            ],
            "adapter_meta": {
                "name": "platform/command",
                "description": "One-line action and returned fields",
                "domain": "www.example.com",
                "args": {"query": {"required": True, "description": "Search query"}},
                "readOnly": True,
                "example": "agent-browser-cli site platform/command value",
            },
            "tiers": [
                {"tier": 1, "method": "fetch with credentials include"},
                {"tier": 2, "method": "fetch with copied Bearer/CSRF headers"},
                {"tier": 3, "method": "invoke page store/webpack/internal state from JS"},
            ],
        }
    )

def _common_driver():
    ensure_started()
    srv = _load_server()
    srv.ensure_config_js()
    driver = quiet_call(srv.get_driver)
    return srv, driver

def cmd_list_tabs(_: argparse.Namespace) -> int:
    _, driver = _common_driver()
    return emit({"tabs": quiet_call(driver.get_all_sessions), "default_session_id": quiet_call(driver.get_default_session_id)})

def cmd_switch_tab(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    if not args.session_id and not args.url_pattern:
        return fail("switch-tab requires --session-id or --url-pattern")
    sid = quiet_call(srv.switch_session, session_id=args.session_id, url_pattern=args.url_pattern)
    return emit({"active_session_id": sid, "tabs": quiet_call(srv.compact_tabs)})

def cmd_open_url(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(quiet_call(srv.open_url, url=args.url, session_id=args.session_id, timeout=args.timeout))

def cmd_open_new_tab(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(quiet_call(srv.open_new_tab, url=args.url))

def cmd_scan_page(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    result = quiet_call(
        srv.scan_page,
        session_id=args.session_id,
        text_only=args.text_only,
        cutlist=not args.no_cutlist,
        maxchars=args.maxchars,
        instruction=args.instruction,
        extra_js=read_text_arg(args.extra_js, args.extra_js_file),
    )
    if args.save_path:
        result["saved_to"] = write_json(args.save_path, result)
    return emit(result)

def cmd_execute_js(args: argparse.Namespace) -> int:
    srv, driver = _common_driver()
    script = read_text_arg(args.script, args.file)
    if not script.strip():
        return fail("execute-js requires script text or --file")
    if args.session_id is not None:
        quiet_call(srv.switch_session, session_id=args.session_id)
    if args.raw_driver:
        result = quiet_call(driver.execute_js, script, session_id=args.session_id, timeout=args.timeout)
    else:
        result = quiet_call(srv.execute_js, script=script, session_id=args.session_id, no_monitor=args.no_monitor)
    if args.save_path:
        result["saved_to"] = write_json(args.save_path, result)
    return emit(result)

def cmd_cdp_command(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(
        quiet_call(
            srv.cdp_command,
            method=args.method,
            params_json=read_json_arg(args.params_json, args.params_file, default="{}"),
            session_id=args.session_id,
            tab_id=args.tab_id,
        )
    )

def cmd_cdp_batch(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(quiet_call(srv.cdp_batch, batch_json=read_json_arg(args.batch_json, args.batch_file), session_id=args.session_id))

def cmd_get_cookies(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    result = quiet_call(srv.get_cookies, session_id=args.session_id, tab_id=args.tab_id)
    if args.save_path:
        result["saved_to"] = write_json(args.save_path, result)
    return emit(result)

def cmd_list_extensions(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(quiet_call(srv.list_extensions, session_id=args.session_id))

def cmd_capture_page_screenshot(args: argparse.Namespace) -> int:
    srv, _ = _common_driver()
    return emit(
        quiet_call(
            srv.capture_page_screenshot,
            session_id=args.session_id,
            tab_id=args.tab_id,
            format=args.format,
            save_path=args.save_path,
        )
    )

def discourse_extract_script(
    url: str,
    min_likes: int,
    *,
    batch_size: int = 2,
    request_delay_ms: int = 250,
    retry_delay_ms: int = 1500,
    retries: int = 4,
    fetch_missing_posts: bool = False,
) -> str:
    return f"""
const inputUrl = {json.dumps(url)};
const minLikes = {int(min_likes)};
const batchSize = {max(1, int(batch_size))};
const requestDelayMs = {max(0, int(request_delay_ms))};
const retryDelayMs = {max(0, int(retry_delay_ms))};
const maxRetries = {max(0, int(retries))};
const fetchMissingPosts = {str(bool(fetch_missing_posts)).lower()};
const promptKeywords = [
  'prompt', 'negative prompt', 'image prompt', 'midjourney', 'stable diffusion',
  'sdxl', 'flux', 'comfyui', 'mj', '生图', '提示词', '正向提示词', '负面提示词',
  '反向提示词', '咒语', '关键词', '生成图', '出图', '文生图'
];
function cleanText(text) {{
  return String(text || '')
    .replace(/\\u00a0/g, ' ')
    .replace(/[ \\t]+\\n/g, '\\n')
    .replace(/\\n{{3,}}/g, '\\n\\n')
    .trim();
}}
function topicJsonUrl(rawUrl) {{
  const u = new URL(rawUrl, location.href);
  let path = u.pathname.replace(/\\/+$/, '');
  if (!path.endsWith('.json')) path += '.json';
  u.pathname = path;
  u.search = '';
  return u.href;
}}
function postUrl(topicUrl, postNumber) {{
  const u = new URL(topicUrl, location.href);
  u.search = '';
  u.hash = '';
  return u.href.replace(/\\/+$/, '') + '/' + postNumber;
}}
function postLikes(post) {{
  let count = Number(post.like_count || post.likes || 0) || 0;
  for (const action of (post.actions_summary || [])) {{
    const marker = String(action.id ?? action.name ?? action.action_type ?? '').toLowerCase();
    if (marker === '2' || marker === 'like' || marker.includes('like')) {{
      count = Math.max(count, Number(action.count || 0) || 0);
    }}
  }}
  return count;
}}
function looksLikePrompt(text, codeBlocks) {{
  const hay = cleanText([text, ...codeBlocks].join('\\n')).toLowerCase();
  if (codeBlocks.some(x => cleanText(x).length >= 80)) return true;
  return promptKeywords.some(k => hay.includes(k.toLowerCase()));
}}
function promptCandidates(text, codeBlocks) {{
  const candidates = [];
  for (const block of codeBlocks) {{
    const cleaned = cleanText(block);
    if (cleaned.length >= 20) candidates.push({{ source: 'code', text: cleaned }});
  }}
  if (!candidates.length) {{
    const cleaned = cleanText(text);
    if (cleaned.length >= 40) candidates.push({{ source: 'post_text', text: cleaned.slice(0, 12000) }});
  }}
  return candidates;
}}
function imageItems(doc, baseUrl) {{
  return Array.from(doc.querySelectorAll('img'))
    .map((img) => {{
      const raw = img.getAttribute('src') || img.getAttribute('data-src') || img.getAttribute('data-original-src') || '';
      if (!raw) return null;
      let src = raw;
      try {{ src = new URL(raw, baseUrl).href; }} catch (_e) {{}}
      const cls = img.getAttribute('class') || '';
      const alt = img.getAttribute('alt') || '';
      const width = Number(img.getAttribute('width') || img.naturalWidth || 0) || 0;
      const height = Number(img.getAttribute('height') || img.naturalHeight || 0) || 0;
      const lower = src.toLowerCase();
      if (lower.includes('/emoji/') || lower.includes('letter_avatar') || lower.includes('/user_avatar/')) return null;
      if (/emoji|avatar/.test(cls)) return null;
      return {{ src, alt, width, height }};
    }})
    .filter(Boolean);
}}
function sleep(ms) {{ return new Promise(resolve => setTimeout(resolve, ms)); }}
const jsonUrl = topicJsonUrl(inputUrl);
const response = await fetch(jsonUrl, {{ credentials: 'include', headers: {{ 'accept': 'application/json' }} }});
if (!response.ok) throw new Error('Discourse JSON fetch failed: ' + response.status + ' ' + response.statusText + ' ' + jsonUrl);
const firstTopic = await response.json();
const parser = new DOMParser();
const pagedTopics = [firstTopic];
const highestPostNumber = Number(firstTopic.highest_post_number || 0) || 0;
const pageCount = Math.max(1, Math.ceil(highestPostNumber / 20));
for (let page = 2; page <= pageCount; page++) {{
  const pageUrl = new URL(jsonUrl);
  pageUrl.searchParams.set('page', String(page));
  const pageRes = await fetch(pageUrl.href, {{ credentials: 'include', headers: {{ 'accept': 'application/json' }} }});
  if (!pageRes.ok) {{
    fetchErrors.push({{ page, status: pageRes.status, url: pageUrl.href }});
    continue;
  }}
  pagedTopics.push(await pageRes.json());
  if (requestDelayMs) await sleep(requestDelayMs);
}}
const topic = firstTopic;
const initialPosts = pagedTopics.flatMap(topicPage => (((topicPage || {{}}).post_stream || {{}}).posts || []));
const stream = (((topic || {{}}).post_stream || {{}}).stream || []).map(x => Number(x)).filter(Boolean);
const postsById = new Map(initialPosts.map(post => [Number(post.id), post]));
const fetchErrors = [];
async function fetchPostById(postId) {{
  const postApiUrl = new URL('/posts/' + postId + '.json', jsonUrl).href;
  let lastStatus = null;
  let lastError = '';
  for (let attempt = 0; attempt <= maxRetries; attempt++) {{
    try {{
      const res = await fetch(postApiUrl, {{ credentials: 'include', headers: {{ 'accept': 'application/json' }} }});
      lastStatus = res.status;
      if (res.ok) return await res.json();
      if (![403, 429, 502, 503, 504].includes(res.status)) {{
        fetchErrors.push({{ post_id: postId, status: res.status, url: postApiUrl, attempt }});
        return null;
      }}
    }} catch (error) {{
      lastError = String(error);
    }}
    if (attempt < maxRetries) await sleep(retryDelayMs * (attempt + 1));
  }}
  const payload = {{ post_id: postId, url: postApiUrl, attempts: maxRetries + 1 }};
  if (lastStatus) payload.status = lastStatus;
  if (lastError) payload.error = lastError;
  fetchErrors.push(payload);
  return null;
}}
async function fetchPostBatch(batch) {{
  if (batchSize <= 1) {{
    const results = [];
    for (const postId of batch) {{
      results.push(await fetchPostById(postId));
      if (requestDelayMs) await sleep(requestDelayMs);
    }}
    return results;
  }}
  return await Promise.all(batch.map(fetchPostById));
}}
if (fetchMissingPosts) {{
  const missingPostIds = stream.filter(postId => !postsById.has(postId));
  for (let index = 0; index < missingPostIds.length; index += batchSize) {{
    const batch = missingPostIds.slice(index, index + batchSize);
    const fetched = await fetchPostBatch(batch);
    for (const post of fetched) {{
      if (post && post.id) postsById.set(Number(post.id), post);
    }}
    if (requestDelayMs) await sleep(requestDelayMs);
  }}
}}
const posts = (stream.length ? stream.map(id => postsById.get(id)).filter(Boolean) : initialPosts)
  .sort((a, b) => Number(a.post_number || 0) - Number(b.post_number || 0));
const items = [];
for (const post of posts) {{
  const likes = postLikes(post);
  if (likes < minLikes) continue;
  const html = post.cooked || '';
  const doc = parser.parseFromString(html, 'text/html');
  const codeBlocks = Array.from(doc.querySelectorAll('pre code, pre, code'))
    .map(node => cleanText(node.innerText || node.textContent || ''))
    .filter(Boolean);
  const text = cleanText(doc.body ? doc.body.innerText : '');
  if (!looksLikePrompt(text, codeBlocks)) continue;
  items.push({{
    topic_title: topic.title || document.title || '',
    topic_url: inputUrl,
    json_url: jsonUrl,
    post_id: post.id,
    post_number: post.post_number,
    url: postUrl(inputUrl, post.post_number),
    username: post.username || '',
    name: post.name || '',
    created_at: post.created_at || '',
    like_count: likes,
    text,
    code_blocks: codeBlocks,
    prompt_candidates: promptCandidates(text, codeBlocks),
    images: imageItems(doc, inputUrl)
  }});
}}
return {{
  status: 'success',
  source: 'discourse-json',
  topic_title: topic.title || document.title || '',
  topic_url: inputUrl,
  json_url: jsonUrl,
  min_likes: minLikes,
  topic_id: topic.id || null,
  highest_post_number: topic.highest_post_number || null,
  stream_count: stream.length,
  fetched_post_count: posts.length,
  fetch_error_count: fetchErrors.length,
  fetch_errors: fetchErrors,
  total_posts: posts.length,
  count: items.length,
  items
}};
""".strip()

def safe_name(text: str, fallback: str = "item") -> str:
    normalized = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip())
    normalized = normalized.strip(".-")
    return normalized[:80] or fallback

def download_file(url: str, path: Path, *, referer: str) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    headers = {
        "User-Agent": "Mozilla/5.0 agent-browser-cli",
        "Referer": referer,
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    }
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
            path.write_bytes(data)
            return {"status": "ok", "url": url, "saved_to": str(path), "bytes": len(data)}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"status": "failed", "url": url, "saved_to": str(path), "error": str(exc)}

def image_extension(url: str) -> str:
    path = urllib.parse.urlparse(url).path
    suffix = Path(path).suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}:
        return suffix
    return ".jpg"

def write_discourse_artifacts(data: dict[str, Any], out_dir: Path, *, download_images: bool) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    downloads: list[dict[str, Any]] = []
    for item in data.get("items", []):
        post_number = str(item.get("post_number") or item.get("post_id") or "post")
        post_dir = out_dir / f"post-{int(post_number):04d}" if post_number.isdigit() else out_dir / safe_name(post_number, "post")
        post_dir.mkdir(parents=True, exist_ok=True)
        item["artifact_dir"] = str(post_dir)
        prompt_text = "\n\n---\n\n".join(c.get("text", "") for c in item.get("prompt_candidates", []) if c.get("text"))
        if prompt_text:
            item["prompt_file"] = write_text(post_dir / "prompt.txt", prompt_text)
        item["post_file"] = write_text(post_dir / "post.txt", item.get("text", ""))
        if download_images:
            for idx, image in enumerate(item.get("images", []), start=1):
                src = image.get("src", "")
                if not src:
                    continue
                target = post_dir / f"source-image-{idx:02d}{image_extension(src)}"
                result = download_file(src, target, referer=item.get("url") or data.get("topic_url") or "")
                image["download"] = result
                downloads.append({"post_number": item.get("post_number"), **result})
    extracted_path = write_json(out_dir / "extracted.json", data)
    jsonl_path = out_dir / "prompts.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as handle:
        for item in data.get("items", []):
            prompt_text = "\n\n---\n\n".join(c.get("text", "") for c in item.get("prompt_candidates", []) if c.get("text"))
            handle.write(json.dumps({**item, "prompt_text": prompt_text}, ensure_ascii=False) + "\n")
    lines = [
        f"# {data.get('topic_title') or 'Discourse Extract'}",
        "",
        f"- topic_url: {data.get('topic_url', '')}",
        f"- json_url: {data.get('json_url', '')}",
        f"- min_likes: {data.get('min_likes')}",
        f"- extracted_count: {data.get('count')}",
        "",
    ]
    for item in data.get("items", []):
        lines.extend(
            [
                f"## Post {item.get('post_number')} by {item.get('username')} ({item.get('like_count')} likes)",
                "",
                f"- url: {item.get('url')}",
                f"- artifact_dir: {item.get('artifact_dir')}",
                f"- images: {len(item.get('images', []))}",
                f"- prompt_file: {item.get('prompt_file', '')}",
                "",
            ]
        )
    readme_path = write_text(out_dir / "README.md", "\n".join(lines))
    return {"extracted_json": extracted_path, "prompts_jsonl": str(jsonl_path.resolve()), "readme": readme_path, "downloads": downloads}

def cmd_discourse_extract(args: argparse.Namespace) -> int:
    srv, driver = _common_driver()
    if args.new_tab:
        quiet_call(srv.open_new_tab, args.url)
        time.sleep(args.open_wait)
    else:
        quiet_call(srv.open_url, args.url, session_id=args.session_id, timeout=args.timeout)
        time.sleep(args.open_wait)
    script = discourse_extract_script(
        args.url,
        args.min_likes,
        batch_size=args.batch_size,
        request_delay_ms=args.request_delay_ms,
        retry_delay_ms=args.retry_delay_ms,
        retries=args.retries,
        fetch_missing_posts=args.fetch_missing_posts,
    )
    if args.session_id is not None:
        quiet_call(srv.switch_session, session_id=args.session_id)
    raw_result = quiet_call(driver.execute_js, script, session_id=args.session_id, timeout=args.extract_timeout)
    data = raw_result.get("data") if isinstance(raw_result, dict) else None
    if not isinstance(data, dict):
        return fail("discourse extraction returned unexpected payload", details=raw_result)
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else ARTIFACT_DIR / "discourse" / now_slug()
    artifacts = write_discourse_artifacts(data, out_dir, download_images=args.download_images)
    data["artifacts"] = artifacts
    data["out_dir"] = str(out_dir)
    write_json(out_dir / "extracted.json", data)
    return emit(data)

def _bridge_devtools_reachable(port: int = BRIDGE_PORT) -> dict[str, Any] | None:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/version")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read())
    except Exception:
        return None

def _bridge_tabs(port: int = BRIDGE_PORT) -> list[dict[str, Any]]:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/json/list")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read())
    except Exception:
        return []

def _read_bridge_state() -> dict[str, Any]:
    try:
        return json.loads(BRIDGE_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _write_bridge_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BRIDGE_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def _read_bindings() -> dict[str, dict[str, Any]]:
    try:
        return json.loads(BINDINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _write_bindings(bindings: dict[str, dict[str, Any]]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BINDINGS_FILE.write_text(json.dumps(bindings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def _read_owned_tabs() -> list[str]:
    try:
        return json.loads(OWNERSHIP_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []

def _write_owned_tabs(tabs: list[str]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    OWNERSHIP_FILE.write_text(json.dumps(tabs, ensure_ascii=False) + "\n", encoding="utf-8")

def _infer_windows_home_path() -> Path:
    explicit = os.environ.get("AGENT_BROWSER_WINDOWS_HOME")
    if explicit:
        return Path(explicit)
    users_root = Path("/mnt/c/Users")
    preferred = [os.environ.get("AGENT_BROWSER_WINDOWS_USER"), os.environ.get("USERNAME"), os.environ.get("USER"), Path.home().name]
    if users_root.is_dir():
        entries = [p for p in users_root.iterdir() if p.is_dir()]
        for name in preferred:
            if not name:
                continue
            for entry in entries:
                if entry.name.lower() == str(name).lower():
                    return entry
    return users_root / Path.home().name

def _latest_chrome_binary(root: Path) -> str:
    candidates = sorted(root.glob("*/chrome-win64/chrome.exe"), reverse=True) if root.exists() else []
    return str(candidates[0]) if candidates else str(root / "chrome.exe")

_WINDOWS_HOME = _infer_windows_home_path()
_MANAGED_CHROME_ROOT = Path(os.environ.get("AGENT_BROWSER_CHROME_BINARY_ROOT", str(_WINDOWS_HOME / "AppData/Local/agent-browser-cli/chrome-for-testing")))
MANAGED_CHROME_BINARY = os.environ.get("AGENT_BROWSER_CHROME_BINARY", _latest_chrome_binary(_MANAGED_CHROME_ROOT))

MANAGED_CHROME_PROFILE = os.environ.get("AGENT_BROWSER_CHROME_PROFILE", str(_WINDOWS_HOME / "AppData/Local/CodexChrome"))

MANAGED_CHROME_EXTENSION = os.environ.get("AGENT_BROWSER_EXTENSION_DIR", str(Path.home() / ".local/share/agent-browser-cli/managed-extension"))

MANAGED_CHROME_PORT = int(os.environ.get("AGENT_BROWSER_CHROME_PORT", "19221"))

def _find_chrome_binary() -> str | None:
    state = _read_bridge_state()
    if isinstance(state, dict):
        chrome = state.get("chrome", {})
        binary = chrome.get("chrome_binary", {})
        if binary.get("exists") and binary.get("path"):
            wsl_path = "/mnt/c" + str(binary["path"])[2:].replace("\\", "/")
            if Path(wsl_path).exists():
                return wsl_path
    if Path(MANAGED_CHROME_BINARY).exists():
        return MANAGED_CHROME_BINARY
    return None

def _launch_managed_chrome(port: int = BRIDGE_PORT) -> dict[str, Any]:
    chrome = _find_chrome_binary()
    if not chrome:
        return {"ok": False, "error": "Managed Chrome for Testing binary not found", "expected": MANAGED_CHROME_BINARY}
    profile = MANAGED_CHROME_PROFILE
    extension = MANAGED_CHROME_EXTENSION
    chrome_port = MANAGED_CHROME_PORT
    cmd = [
        chrome,
        f"--remote-debugging-port={chrome_port}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
    ]
    if Path(extension).is_dir():
        cmd.append(f"--load-extension={extension}")
    cmd.append("about:blank")
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as exc:
        return {"ok": False, "error": f"Failed to launch managed Chrome: {exc}"}
    deadline = time.time() + 10
    while time.time() < deadline:
        info = _bridge_devtools_reachable(port)
        if info:
            return {"ok": True, "launched": True, "browser_url": f"http://127.0.0.1:{port}", "ws_endpoint": info.get("webSocketDebuggerUrl", ""), "chrome_binary": chrome, "profile": profile, "isolated": True}
        time.sleep(0.5)
    return {"ok": False, "error": "Managed Chrome launched but DevTools not reachable within timeout", "chrome_binary": chrome, "profile": profile, "action": "agent-browser-cli bridge-health"}

def cmd_bridge_up(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    if info:
        state = {"ok": True, "launched": False, "browser_url": f"http://127.0.0.1:{port}", "ws_endpoint": info.get("webSocketDebuggerUrl", "")}
        _write_bridge_state(state)
        return emit(state)
    result = _launch_managed_chrome(port)
    if result.get("ok"):
        _write_bridge_state(result)
    return emit(result)

def cmd_bridge_health(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    tabs = _bridge_tabs(port)
    healthy = info is not None
    return emit({"ok": healthy, "port": port, "devtools_reachable": healthy, "tab_count": len(tabs), "version_info": info})

def cmd_bridge_state(_: argparse.Namespace) -> int:
    state = _read_bridge_state()
    if not state:
        return emit({"ok": False, "error": "No bridge state file", "path": str(BRIDGE_STATE_FILE), "action": "agent-browser-cli bridge-up"})
    info = _bridge_devtools_reachable(BRIDGE_PORT)
    live = info is not None
    # Extract compact summary to avoid dumping 100KB+ state file
    chrome = state.get("chrome", {})
    compact = {
        "ok": live,
        "live": live,
        "port": BRIDGE_PORT,
        "chrome_binary": chrome.get("chrome_binary", {}).get("path", ""),
        "chrome_version": chrome.get("chrome_binary", {}).get("version", ""),
        "profile_dir": chrome.get("profile_dir", {}).get("windows_path", ""),
        "devtools_ok": bool(chrome.get("devtools", {}).get("ok")),
        "cdp_http_running": bool(chrome.get("cdp_http", {}).get("running")),
        "state_file": str(BRIDGE_STATE_FILE),
        "generated_at": state.get("generated_at", ""),
    }
    if not live:
        compact["action"] = "agent-browser-cli bridge-up"
    return emit(compact)

def cmd_chrome_state(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    info = _bridge_devtools_reachable(port)
    tabs = _bridge_tabs(port)
    ext_path = None
    try:
        srv = _load_server()
        ext_path = str(srv.chrome_extension_dir())
    except Exception:
        pass
    return emit({
        "ok": info is not None,
        "port": port,
        "devtools": info,
        "tabs": tabs,
        "tab_count": len(tabs),
        "extension_path": ext_path,
    })

def cmd_browser_hygiene(args: argparse.Namespace) -> int:
    phase = args.phase
    execute = args.execute
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    tabs = _bridge_tabs(port)
    owned = set(_read_owned_tabs())
    to_close: list[dict[str, Any]] = []
    to_keep: list[dict[str, Any]] = []

    for tab in tabs:
        tid = tab.get("id", "")
        url = tab.get("url", "")
        title = tab.get("title", "")
        is_blank = url in ("", "about:blank", "chrome://newtab/")
        is_owned = tid in owned
        if phase == "pre":
            if is_blank or (is_owned and url == "about:blank"):
                to_close.append(tab)
            else:
                to_keep.append(tab)
        elif phase == "post":
            if is_owned:
                to_close.append(tab)
            else:
                to_keep.append(tab)
        else:
            to_keep.append(tab)

    closed_count = 0
    if execute and to_close:
        for tab in to_close:
            tid = tab.get("id", "")
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/json/close/{tid}")
                urllib.request.urlopen(req, timeout=3)
                closed_count += 1
            except Exception:
                pass
        remaining_owned = [t for t in owned if t not in {tab.get("id", "") for tab in to_close}]
        _write_owned_tabs(remaining_owned)

    return emit({"ok": True, "phase": phase, "execute": execute, "closed_count": closed_count if execute else len(to_close), "kept_count": len(to_keep), "would_close": [{"id": t.get("id"), "url": t.get("url", "")[:120]} for t in to_close] if not execute else []})

def cmd_tabs_cleanup(args: argparse.Namespace) -> int:
    port = getattr(args, "port", BRIDGE_PORT) or BRIDGE_PORT
    tabs = _bridge_tabs(port)
    owned = set(_read_owned_tabs())
    url_pattern = getattr(args, "url_pattern", None)
    include_unowned = getattr(args, "include_unowned", False)
    to_close: list[dict[str, Any]] = []

    for tab in tabs:
        tid = tab.get("id", "")
        url = tab.get("url", "")
        is_owned = tid in owned
        if not is_owned and not include_unowned:
            continue
        if url_pattern and url_pattern not in url:
            continue
        if not url_pattern and not is_owned:
            continue
        to_close.append(tab)

    if args.execute:
        closed = 0
        for tab in to_close:
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/json/close/{tab.get('id', '')}")
                urllib.request.urlopen(req, timeout=3)
                closed += 1
            except Exception:
                pass
        remaining_owned = [t for t in owned if t not in {tab.get("id", "") for tab in to_close}]
        _write_owned_tabs(remaining_owned)
        return emit({"ok": True, "mode": "execute", "closed_count": closed, "total_tabs": len(tabs)})
    return emit({"ok": True, "mode": "dry-run", "would_close": [{"id": t.get("id"), "url": t.get("url", "")[:120], "title": t.get("title", "")[:80]} for t in to_close], "would_close_count": len(to_close), "total_tabs": len(tabs)})
