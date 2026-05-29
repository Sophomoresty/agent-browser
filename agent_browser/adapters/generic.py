"""Generic adapters — universal extractors for any site."""

from __future__ import annotations

import re

from agent_browser.adapters.base import ActionDef, AdapterBase, AdapterResult, AuthMode


class GenericArticleAdapter(AdapterBase):
    domain = ""
    domain_patterns = ["*"]
    auth_mode = AuthMode.PUBLIC
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(name="extract", description="Extract article content using readability", params={}),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        try:
            resp = self._http_get(url)
            html = resp.text
            from agent_browser.simplify import simplify_html

            simplified = simplify_html(html)
            title_match = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL)
            title = title_match.group(1).strip() if title_match else ""
            title = re.sub(r"<[^>]+>", "", title)
            return AdapterResult(
                ok=True,
                data={
                    "title": title,
                    "content": simplified[:5000],
                    "url": url,
                    "content_length": len(simplified),
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))


class GenericDownloadAdapter(AdapterBase):
    domain = ""
    domain_patterns = ["*"]
    auth_mode = AuthMode.COOKIE
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "download": ActionDef(
                name="download", description="Download video/audio/file from page", params={"output": "output path"}
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        output = kwargs.get("output", "/tmp/ab_download")
        if url.endswith(".m3u8") or "m3u8" in url:
            from agent_browser.media_hls import download_hls

            return AdapterResult(**download_hls(url, output, cookies=self.cookies))
        if url.endswith(".mpd") or "dash" in url.lower():
            from agent_browser.media_dash import download_dash

            return AdapterResult(**download_dash(url, output, cookies=self.cookies))
        try:
            import os

            import httpx

            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0"}
            if self.cookies:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            with httpx.Client(timeout=120, follow_redirects=True) as client:
                with client.stream("GET", url, headers=headers) as resp:
                    resp.raise_for_status()
                    with open(output, "wb") as f:
                        for chunk in resp.iter_bytes(65536):
                            f.write(chunk)
            size = os.path.getsize(output)
            return AdapterResult(ok=True, artifacts=[output], data={"size_bytes": size})
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))


class GenericTableAdapter(AdapterBase):
    domain = ""
    domain_patterns = ["*"]
    auth_mode = AuthMode.PUBLIC
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "extract": ActionDef(name="extract", description="Extract tables from page as JSON", params={}),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        try:
            resp = self._http_get(url)
            html = resp.text
            tables = self._parse_tables(html)
            return AdapterResult(ok=True, data={"tables": tables, "count": len(tables)})
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _parse_tables(self, html: str) -> list[list[list[str]]]:
        tables = []
        for table_match in re.finditer(r"<table[^>]*>(.*?)</table>", html, re.DOTALL):
            rows = []
            for row_match in re.finditer(r"<tr[^>]*>(.*?)</tr>", table_match.group(1), re.DOTALL):
                cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_match.group(1), re.DOTALL)
                cells = [re.sub(r"<[^>]+>", "", c).strip() for c in cells]
                if cells:
                    rows.append(cells)
            if rows:
                tables.append(rows)
        return tables


class GenericGalleryAdapter(AdapterBase):
    domain = ""
    domain_patterns = ["*"]
    auth_mode = AuthMode.COOKIE
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "download": ActionDef(
                name="download", description="Download all images from page", params={"output_dir": "output directory"}
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        output_dir = kwargs.get("output_dir", "/tmp/ab_gallery")
        import os

        os.makedirs(output_dir, exist_ok=True)
        try:
            resp = self._http_get(url)
            html = resp.text
            img_urls = re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', html)
            img_urls = [u for u in img_urls if u.startswith("http") and not u.endswith(".svg")]
            downloaded = []
            import httpx

            headers = {"User-Agent": "Mozilla/5.0", "Referer": url}
            with httpx.Client(timeout=30, follow_redirects=True) as client:
                for i, img_url in enumerate(img_urls[:50]):
                    ext = os.path.splitext(img_url.split("?")[0])[1] or ".jpg"
                    out_path = os.path.join(output_dir, f"img_{i:03d}{ext}")
                    try:
                        r = client.get(img_url, headers=headers)
                        r.raise_for_status()
                        with open(out_path, "wb") as f:
                            f.write(r.content)
                        downloaded.append(out_path)
                    except Exception:
                        pass
            return AdapterResult(ok=True, artifacts=downloaded, data={"count": len(downloaded)})
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))


class GenericFormAdapter(AdapterBase):
    domain = ""
    domain_patterns = ["*"]
    auth_mode = AuthMode.COOKIE
    tier = 1

    @property
    def actions(self) -> dict[str, ActionDef]:
        return {
            "detect": ActionDef(name="detect", description="Detect forms on page and list fields"),
            "fill": ActionDef(
                name="fill", description="Auto-fill form fields", params={"fields": "JSON dict of field_name:value"}
            ),
            "submit": ActionDef(
                name="submit",
                description="Submit the first/specified form",
                params={"form_index": "0-based form index (default 0)"},
            ),
        }

    def execute(self, action: str, url: str, **kwargs) -> AdapterResult:
        if action == "detect":
            return self._detect_forms(url)
        if action == "fill":
            fields = kwargs.get("fields", {})
            if isinstance(fields, str):
                import json

                fields = json.loads(fields)
            return self._fill_form(url, fields)
        if action == "submit":
            form_index = int(kwargs.get("form_index", 0))
            return self._submit_form(url, form_index)
        return AdapterResult(ok=False, error=f"unknown action: {action}")

    def _detect_forms(self, url: str) -> AdapterResult:
        try:
            resp = self._http_get(url)
            html = resp.text
            forms = []
            for i, form_match in enumerate(re.finditer(r"<form([^>]*)>(.*?)</form>", html, re.DOTALL)):
                attrs_str = form_match.group(1)
                form_html = form_match.group(2)
                action_match = re.search(r'action=["\']([^"\']*)["\']', attrs_str)
                method_match = re.search(r'method=["\']([^"\']*)["\']', attrs_str)
                fields = []
                for inp in re.finditer(r"<(?:input|textarea|select)([^>]*)>", form_html, re.I):
                    inp_attrs = inp.group(1)
                    name = re.search(r'name=["\']([^"\']*)["\']', inp_attrs)
                    type_ = re.search(r'type=["\']([^"\']*)["\']', inp_attrs)
                    placeholder = re.search(r'placeholder=["\']([^"\']*)["\']', inp_attrs)
                    fields.append(
                        {
                            "name": name.group(1) if name else "",
                            "type": type_.group(1) if type_ else "text",
                            "placeholder": placeholder.group(1) if placeholder else "",
                        }
                    )
                forms.append(
                    {
                        "index": i,
                        "action": action_match.group(1) if action_match else "",
                        "method": (method_match.group(1) if method_match else "GET").upper(),
                        "fields": fields,
                    }
                )
            return AdapterResult(ok=True, data={"forms": forms, "count": len(forms)})
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))

    def _fill_form(self, url: str, fields: dict) -> AdapterResult:
        from urllib.parse import urlencode

        return AdapterResult(
            ok=True,
            data={
                "url": url,
                "fields_prepared": fields,
                "encoded": urlencode(fields),
                "hint": "Use 'ab do @eN fill --value ...' for browser-based fill, or submit with encoded data",
            },
        )

    def _submit_form(self, url: str, form_index: int) -> AdapterResult:
        try:
            resp = self._http_get(url)
            html = resp.text
            forms = list(re.finditer(r"<form([^>]*)>(.*?)</form>", html, re.DOTALL))
            if form_index >= len(forms):
                return AdapterResult(ok=False, error=f"form index {form_index} not found (page has {len(forms)} forms)")
            form_attrs = forms[form_index].group(1)
            action_match = re.search(r'action=["\']([^"\']*)["\']', form_attrs)
            method_match = re.search(r'method=["\']([^"\']*)["\']', form_attrs)
            action_url = action_match.group(1) if action_match else url
            method = (method_match.group(1) if method_match else "GET").upper()
            if not action_url.startswith("http"):
                from urllib.parse import urljoin

                action_url = urljoin(url, action_url)
            return AdapterResult(
                ok=True,
                data={
                    "action_url": action_url,
                    "method": method,
                    "hint": "Pass fields via fill action first, then submit",
                },
            )
        except Exception as exc:
            return AdapterResult(ok=False, error=str(exc))
