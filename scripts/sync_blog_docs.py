#!/usr/bin/env python3
"""
Sync latest blog tutorials from https://gptcodexs.com/sitemap.xml into
docs/articles/ of dreric2026/gpt-recharge-guide, and update README.md index.

Zero external dependencies (Python 3 standard library only).
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SITE_ORIGIN = "https://gptcodexs.com"
SITEMAP_URL = f"{SITE_ORIGIN}/sitemap.xml"
REF_PARAM = "ref=github"
BRAND_NAME = "CodexHub · 码核 AI"

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTICLES_DIR = REPO_ROOT / "docs" / "articles"
README_PATH = REPO_ROOT / "README.md"

START_MARKER = "<!-- AUTO-SYNC-START -->"
END_MARKER = "<!-- AUTO-SYNC-END -->"


def fetch_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; CodexHubDocsSync/1.0; +https://gptcodexs.com)"
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def normalize_url(href: str) -> str:
    href = href.strip()
    if not href:
        return f"{SITE_ORIGIN}/?{REF_PARAM}"
    if href.startswith("/"):
        full = f"{SITE_ORIGIN}{href}"
    elif href.startswith("http://") or href.startswith("https://"):
        full = href
    else:
        return href

    if full.startswith(SITE_ORIGIN) and "/assets/" not in full:
        if "ref=" not in full:
            if "#" in full:
                base, frag = full.split("#", 1)
                sep = "&" if "?" in base else "?"
                full = f"{base}{sep}{REF_PARAM}#{frag}"
            else:
                sep = "&" if "?" in full else "?"
                full = f"{full}{sep}{REF_PARAM}"
    return full


def clean_brand(text: str) -> str:
    text = re.sub(r"充豹博客|充豹", BRAND_NAME, text)
    text = re.sub(r"顿哥\s*AI", BRAND_NAME, text)
    # Strip any QQ numbers or QQ customer service mentions per brand policy
    text = re.sub(r"联系客服\s*QQ\s*\*{0,2}422070786\*{0,2}", f"通过 [{BRAND_NAME} 官网]({SITE_ORIGIN}/?{REF_PARAM}) 联系在线客服", text)
    text = re.sub(r"客服\s*QQ\s*[:：]?\s*\*{0,2}\d{5,12}\*{0,2}", f"{BRAND_NAME} 官网在线客服", text)
    text = re.sub(r"\*{0,2}422070786\*{0,2}", "", text)
    text = re.sub(r"邮箱\s*[或/]\s*QQ", "邮箱", text)
    return text


def parse_sitemap(xml_text: str) -> List[Tuple[str, str, str]]:
    """Return list of (lastmod, slug, url) for /blog/*.html sorted newest first."""
    root = ET.fromstring(xml_text)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    items: List[Tuple[str, str, str]] = []
    for url_el in root.findall("sm:url", ns):
        loc_el = url_el.find("sm:loc", ns)
        lastmod_el = url_el.find("sm:lastmod", ns)
        if loc_el is None or not loc_el.text:
            continue
        loc = loc_el.text.strip()
        m = re.match(r"^https?://[^/]+/blog/([a-zA-Z0-9._-]+)\.html$", loc)
        if not m:
            continue
        slug = m.group(1)
        lastmod = (lastmod_el.text.strip() if lastmod_el is not None and lastmod_el.text else "2026-01-01")
        items.append((lastmod, slug, loc))
    items.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return items


class ArticleParser(HTMLParser):
    """Minimal HTML-to-Markdown converter tailored for <article class="post">."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_article = False
        self.article_depth = 0
        self.skip_depth = 0

        self.title = ""
        self.meta_desc = ""
        self.tags: List[str] = []
        self.in_tag_span = False
        self.in_h1 = False
        self.in_meta_p = False

        self.blocks: List[str] = []
        self.buf: List[str] = []
        self.block_type: Optional[str] = None
        self.list_stack: List[Tuple[str, int]] = []
        self.in_li = False
        self.in_callout = False
        self.in_pre = False
        self.in_code = False
        self.in_strong = False
        self.link_href: Optional[str] = None
        self.link_text: List[str] = []

        self.in_table = False
        self.table_rows: List[List[str]] = []
        self.current_row: List[str] = []
        self.in_cell = False
        self.cell_buf: List[str] = []

    def _attr(self, attrs: List[Tuple[str, Optional[str]]], name: str) -> str:
        for k, v in attrs:
            if k == name and v is not None:
                return v
        return ""

    def _flush_buf(self) -> str:
        text = "".join(self.buf)
        self.buf = []
        return re.sub(r"[ \t\r\n]+", " ", text).strip()

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        cls = self._attr(attrs, "class")
        if not self.in_article:
            if tag == "meta" and self._attr(attrs, "name") == "description":
                self.meta_desc = self._attr(attrs, "content").strip()
            if (tag == "article" and "post" in cls.split()) or (tag == "main" and "art-body" in cls.split()):
                self.in_article = True
                self.article_depth = 1
                self.article_tag = tag
            return

        self.article_depth += 1

        if self.skip_depth > 0:
            self.skip_depth += 1
            return

        # Skip CTA box, breadcrumb, meta and tags bar from main body
        if tag == "div" and any(c in cls.split() for c in ("cta-box", "art-cta", "crumb", "art-meta")):
            self.skip_depth = 1
            return
        if tag == "span" and "tag" in cls.split():
            self.in_tag_span = True
            return
        if tag == "p" and "meta" in cls.split():
            self.in_meta_p = True
            return
        if tag == "h1":
            self.in_h1 = True
            self.buf = []
            return

        if tag == "img":
            src = self._attr(attrs, "src")
            alt = clean_brand(self._attr(attrs, "alt") or self.title or "配图")
            if src:
                full_src = f"{SITE_ORIGIN}{src}" if src.startswith("/") else src
                self.blocks.append(f"![{alt}]({full_src})")
            return

        if tag == "div" and "callout" in cls.split():
            self.in_callout = True
            self.buf = []
            return

        if tag in ("h2", "h3", "h4", "p") and not self.in_callout and not self.in_li:
            self.block_type = tag
            self.buf = []
            return

        if tag in ("ul", "ol"):
            self.list_stack.append((tag, 0))
            return

        if tag == "li" and self.list_stack:
            kind, idx = self.list_stack[-1]
            self.list_stack[-1] = (kind, idx + 1)
            self.in_li = True
            self.buf = []
            return

        if tag == "table":
            self.in_table = True
            self.table_rows = []
            return
        if tag == "tr" and self.in_table:
            self.current_row = []
            return
        if tag in ("th", "td") and self.in_table:
            self.in_cell = True
            self.cell_buf = []
            return

        if tag == "pre":
            self.in_pre = True
            self.buf = []
            return
        if tag == "code":
            self.in_code = True
            if not self.in_pre:
                target = self.cell_buf if self.in_cell else (self.link_text if self.link_href is not None else self.buf)
                target.append("`")
            return
        if tag in ("strong", "b"):
            self.in_strong = True
            target = self.cell_buf if self.in_cell else (self.link_text if self.link_href is not None else self.buf)
            target.append("**")
            return
        if tag == "a":
            self.link_href = normalize_url(self._attr(attrs, "href"))
            self.link_text = []
            return
        if tag == "br":
            target = self.cell_buf if self.in_cell else self.buf
            target.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if not self.in_article:
            return

        if self.skip_depth > 0:
            self.skip_depth -= 1
            self.article_depth -= 1
            return

        if tag in ("article", "main") and self.article_depth == 1:
            self.in_article = False
            self.article_depth = 0
            return

        self.article_depth -= 1

        if tag == "span" and self.in_tag_span:
            self.in_tag_span = False
            return
        if tag == "p" and self.in_meta_p:
            self.in_meta_p = False
            return
        if tag == "h1" and self.in_h1:
            self.title = clean_brand(self._flush_buf())
            self.in_h1 = False
            return

        if tag == "a" and self.link_href is not None:
            label = clean_brand("".join(self.link_text).strip())
            href = self.link_href
            self.link_href = None
            self.link_text = []
            if label:
                md_link = f"[{label}]({href})"
                target = self.cell_buf if self.in_cell else self.buf
                target.append(md_link)
            return

        if tag in ("strong", "b") and self.in_strong:
            self.in_strong = False
            target = self.cell_buf if self.in_cell else (self.link_text if self.link_href is not None else self.buf)
            target.append("**")
            return

        if tag == "code" and self.in_code:
            self.in_code = False
            if not self.in_pre:
                target = self.cell_buf if self.in_cell else (self.link_text if self.link_href is not None else self.buf)
                target.append("`")
            return

        if tag == "pre" and self.in_pre:
            code_txt = "".join(self.buf).strip("\n")
            self.buf = []
            self.in_pre = False
            if code_txt:
                self.blocks.append(f"```\n{code_txt}\n```")
            return

        if tag in ("th", "td") and self.in_cell:
            cell_txt = clean_brand(re.sub(r"[ \t\r\n]+", " ", "".join(self.cell_buf)).strip())
            self.current_row.append(cell_txt.replace("|", "\\|"))
            self.in_cell = False
            self.cell_buf = []
            return

        if tag == "tr" and self.in_table:
            if self.current_row:
                self.table_rows.append(self.current_row)
            self.current_row = []
            return

        if tag == "table" and self.in_table:
            self.in_table = False
            if self.table_rows:
                cols = max(len(r) for r in self.table_rows)
                norm = [r + [""] * (cols - len(r)) for r in self.table_rows]
                lines = [
                    "| " + " | ".join(norm[0]) + " |",
                    "| " + " | ".join(["---"] * cols) + " |",
                ]
                for row in norm[1:]:
                    lines.append("| " + " | ".join(row) + " |")
                self.blocks.append("\n".join(lines))
            self.table_rows = []
            return

        if tag == "li" and self.in_li:
            text = clean_brand(self._flush_buf())
            self.in_li = False
            if text and self.list_stack:
                kind, idx = self.list_stack[-1]
                prefix = f"{idx}. " if kind == "ol" else "- "
                indent = "  " * (len(self.list_stack) - 1)
                self.blocks.append(f"{indent}{prefix}{text}")
            return

        if tag in ("ul", "ol") and self.list_stack:
            self.list_stack.pop()
            if not self.list_stack:
                self.blocks.append("")
            return

        if tag == "div" and self.in_callout:
            text = clean_brand(self._flush_buf())
            self.in_callout = False
            if text:
                self.blocks.append(f"> {text}")
            return

        if tag == self.block_type:
            text = clean_brand(self._flush_buf())
            btype = self.block_type
            self.block_type = None
            if text:
                if btype == "h2":
                    self.blocks.append(f"## {text}")
                elif btype == "h3":
                    self.blocks.append(f"### {text}")
                elif btype == "h4":
                    self.blocks.append(f"#### {text}")
                else:
                    self.blocks.append(text)

    def handle_data(self, data: str) -> None:
        if not self.in_article or self.skip_depth > 0:
            return
        if self.in_tag_span:
            t = data.strip()
            if t:
                self.tags.append(t)
            return
        if self.in_meta_p:
            return
        if self.link_href is not None:
            self.link_text.append(data)
            return
        if self.in_cell:
            self.cell_buf.append(data)
            return
        if self.in_h1 or self.block_type or self.in_li or self.in_callout or self.in_pre:
            self.buf.append(data)


def convert_html_to_markdown(html_text: str, lastmod: str, slug: str, source_url: str) -> Tuple[str, str]:
    parser = ArticleParser()
    parser.feed(html_text)

    title = parser.title or slug.replace("-", " ").title()
    desc = clean_brand(parser.meta_desc) or title
    tags = parser.tags or ["ChatGPT", "Codex", "使用指南"]

    # Join blocks cleanly (keeping list items tight)
    out_lines: List[str] = []
    prev_is_list = False
    for blk in parser.blocks:
        if blk == "":
            prev_is_list = False
            continue
        is_list = bool(re.match(r"^\s*(?:- |\d+\. )", blk))
        if out_lines:
            if not (is_list and prev_is_list):
                out_lines.append("")
        out_lines.append(blk)
        prev_is_list = is_list

    body = "\n".join(out_lines).strip()
    source_with_ref = normalize_url(source_url)

    yaml_title = title.replace('"', '\\"')
    yaml_desc = desc.replace('"', '\\"')
    tags_yaml = "\n".join(f"  - {t}" for t in tags[:6])

    md = f"""---
title: "{yaml_title}"
description: "{yaml_desc}"
date: "{lastmod}"
canonical_url: "{source_url}"
tags:
{tags_yaml}
---

# {title}

> 更新日期：{lastmod} ｜ 原文同步自 [{BRAND_NAME} 教程专栏]({source_with_ref})

{body}

---

## 相关入口与延伸阅读

- **官方原号自助升级 / Codex 额度补充**：[{BRAND_NAME}（gptcodexs.com）]({SITE_ORIGIN}/?{REF_PARAM})（支持支付宝 / 微信付款、24h 自助核销与企业对公开票）
- **返回完整百科首页**：[2026 国内 ChatGPT Plus / Pro / Codex 订阅完整指南](../../README.md)
- **查看全部已同步教程**：[教程归档目录](./README.md)
"""
    return title, md


def read_article_meta(md_path: Path) -> Tuple[str, str, str]:
    """Return (date, title, filename) from a synced markdown file."""
    text = md_path.read_text(encoding="utf-8", errors="replace")
    m_date = re.search(r'^date:\s*"?([^"\n]+)"?', text, re.M)
    m_title = re.search(r'^title:\s*"?([^"\n]+)"?', text, re.M)
    date = m_date.group(1).strip() if m_date else "2026-01-01"
    title = m_title.group(1).strip().replace('\\"', '"') if m_title else md_path.stem
    return date, title, md_path.name


def rebuild_indexes() -> None:
    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    metas = [
        read_article_meta(p)
        for p in ARTICLES_DIR.glob("*.md")
        if p.name.lower() != "readme.md"
    ]
    metas.sort(key=lambda x: (x[0], x[2]), reverse=True)

    # 1. Write docs/articles/README.md
    archive_lines = [
        "# 每日同步教程归档",
        "",
        f"> 自动同步自 [{BRAND_NAME} 博客]({SITE_ORIGIN}/blog/?{REF_PARAM})，持续收录 ChatGPT Plus / Pro、Codex 与 AI 编程实战指南。",
        "",
    ]
    for date, title, fname in metas:
        archive_lines.append(f"- `{date}` · [{title}](./{fname})")
    archive_lines.extend(
        [
            "",
            "---",
            f"- [返回完整订阅百科首页](../../README.md) ｜ [访问 {BRAND_NAME} 官网]({SITE_ORIGIN}/?{REF_PARAM})",
            "",
        ]
    )
    (ARTICLES_DIR / "README.md").write_text("\n".join(archive_lines), encoding="utf-8")

    # 2. Update README.md auto-sync section (latest 12)
    if not README_PATH.exists():
        return
    readme = README_PATH.read_text(encoding="utf-8")
    latest_lines = [
        START_MARKER,
        "### 最新同步实战教程（自动更新）",
        "",
    ]
    for date, title, fname in metas[:12]:
        latest_lines.append(f"- `{date}` · [{title}](./docs/articles/{fname})")
    latest_lines.append("")
    latest_lines.append(f"👉 查看全部 {len(metas)} 篇归档教程：[docs/articles/README.md](./docs/articles/README.md)")
    latest_lines.append(END_MARKER)
    block = "\n".join(latest_lines)

    if START_MARKER in readme and END_MARKER in readme:
        pattern = re.compile(
            re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER),
            re.S,
        )
        new_readme = pattern.sub(block, readme)
    else:
        new_readme = readme.rstrip() + "\n\n" + block + "\n"

    README_PATH.write_text(new_readme, encoding="utf-8")


def strip_frontmatter(md_text: str) -> str:
    m = re.match(r"^---\s*\n.*?\n---\s*\n", md_text, re.S)
    return md_text[m.end():].strip() if m else md_text.strip()


def crosspost_devto(title: str, md_text: str, canonical_url: str) -> None:
    api_key = os.environ.get("DEVTO_API_KEY", "").strip()
    if not api_key:
        return
    body = strip_frontmatter(md_text).replace("ref=github", "ref=devto")
    # Remove leading H1 because Dev.to renders title separately
    body = re.sub(r"^#\s+[^\n]+\n+", "", body, count=1)
    payload = {
        "article": {
            "title": title,
            "published": True,
            "body_markdown": body,
            "canonical_url": canonical_url,
            "tags": ["ai", "chatgpt", "programming", "tutorial"],
        }
    }
    req = urllib.request.Request(
        "https://dev.to/api/articles",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "api-key": api_key,
            "User-Agent": "CodexHubDocsSync/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            print(f"[DEVTO] Published: {data.get('url', 'ok')}")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:200]
        print(f"[WARN] Dev.to cross-post HTTP {exc.code}: {err_body}", file=sys.stderr)
    except Exception as exc:
        print(f"[WARN] Dev.to cross-post failed: {exc}", file=sys.stderr)


def crosspost_hashnode(title: str, md_text: str, canonical_url: str) -> None:
    token = os.environ.get("HASHNODE_TOKEN", "").strip()
    pub_id = os.environ.get("HASHNODE_PUB_ID", "").strip()
    if not token or not pub_id:
        return
    body = strip_frontmatter(md_text).replace("ref=github", "ref=hashnode")
    body = re.sub(r"^#\s+[^\n]+\n+", "", body, count=1)
    mutation = """
    mutation PublishPost($input: PublishPostInput!) {
      publishPost(input: $input) {
        post { url }
      }
    }
    """
    variables: Dict[str, object] = {
        "input": {
            "title": title,
            "publicationId": pub_id,
            "contentMarkdown": body,
            "originalArticleURL": canonical_url,
            "tags": [
                {"slug": "chatgpt", "name": "ChatGPT"},
                {"slug": "openai", "name": "OpenAI"},
                {"slug": "ai", "name": "AI"},
                {"slug": "coding", "name": "Coding"},
            ],
        }
    }
    req = urllib.request.Request(
        "https://gql.hashnode.com/",
        data=json.dumps({"query": mutation, "variables": variables}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": token,
            "User-Agent": "CodexHubDocsSync/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            url = (data.get("data") or {}).get("publishPost", {}).get("post", {}).get("url")
            print(f"[HASHNODE] Published: {url or data}")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:200]
        print(f"[WARN] Hashnode cross-post HTTP {exc.code}: {err_body}", file=sys.stderr)
    except Exception as exc:
        print(f"[WARN] Hashnode cross-post failed: {exc}", file=sys.stderr)


def md_to_telegraph_nodes(md_body: str) -> List[object]:
    """Convert simple Markdown body to Telegraph Node array."""
    nodes: List[object] = []
    for raw_line in md_body.splitlines():
        line = raw_line.strip()
        if not line or line == "---":
            continue
        m_img = re.match(r"^!\[([^\]]*)\]\((https?://[^)]+)\)$", line)
        if m_img:
            nodes.append({"tag": "figure", "children": [{"tag": "img", "attrs": {"src": m_img.group(2)}}, {"tag": "figcaption", "children": [m_img.group(1)]}]})
            continue
        if line.startswith("### "):
            nodes.append({"tag": "h4", "children": [line[4:].strip()]})
            continue
        if line.startswith("## "):
            nodes.append({"tag": "h3", "children": [line[3:].strip()]})
            continue
        if line.startswith("> "):
            nodes.append({"tag": "blockquote", "children": [line[2:].strip()]})
            continue
        if line.startswith("|"):
            # Skip markdown table separator rows, flatten data rows cleanly
            if re.match(r"^\|[\s\-:|]+\|$", line):
                continue
            cells = [c.strip().replace("**", "") for c in line.strip("|").split("|")]
            nodes.append({"tag": "p", "children": [" ｜ ".join(cells)]})
            continue
        # Inline markdown links & bold cleanup into paragraph
        clean_line = re.sub(r"^[-*]\s+", "• ", line)
        parts: List[object] = []
        pos = 0
        for m in re.finditer(r"\[([^\]]+)\]\((https?://[^)]+)\)", clean_line):
            if m.start() > pos:
                parts.append(clean_line[pos:m.start()].replace("**", ""))
            parts.append({"tag": "a", "attrs": {"href": m.group(2)}, "children": [m.group(1).replace("**", "")]})
            pos = m.end()
        if pos < len(clean_line):
            parts.append(clean_line[pos:].replace("**", ""))
        if parts:
            nodes.append({"tag": "p", "children": parts})
    return nodes


def crosspost_telegraph(title: str, md_text: str) -> Optional[str]:
    """Publish synced article to Telegraph (zero-config via api.telegra.ph)."""
    token = os.environ.get("TELEGRAPH_ACCESS_TOKEN", "").strip()
    try:
        if not token:
            acct_req = urllib.request.Request(
                "https://api.telegra.ph/createAccount",
                data=json.dumps({
                    "short_name": "CodexHub",
                    "author_name": BRAND_NAME,
                    "author_url": f"{SITE_ORIGIN}/?ref=telegraph",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json", "User-Agent": "CodexHubDocsSync/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(acct_req, timeout=15) as resp:
                acct = json.loads(resp.read().decode("utf-8", errors="replace"))
                token = (acct.get("result") or {}).get("access_token", "")
        if not token:
            return None
        body = strip_frontmatter(md_text).replace("ref=github", "ref=telegraph")
        body = re.sub(r"^#\s+[^\n]+\n+", "", body, count=1)
        nodes = md_to_telegraph_nodes(body)
        page_req = urllib.request.Request(
            "https://api.telegra.ph/createPage",
            data=json.dumps({
                "access_token": token,
                "title": title[:250],
                "author_name": BRAND_NAME,
                "author_url": f"{SITE_ORIGIN}/?ref=telegraph",
                "content": nodes,
                "return_content": False,
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "CodexHubDocsSync/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(page_req, timeout=20) as resp:
            res = json.loads(resp.read().decode("utf-8", errors="replace"))
            url = (res.get("result") or {}).get("url")
            if url:
                print(f"[TELEGRAPH] Published: {url}")
                return url
    except Exception as exc:
        print(f"[WARN] Telegraph cross-post failed: {exc}", file=sys.stderr)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Sync blog articles from gptcodexs.com to docs/articles/")
    ap.add_argument("--limit", type=int, default=2, help="Max new articles to sync per run (default: 2)")
    args = ap.parse_args()

    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    xml_text = fetch_text(SITEMAP_URL)
    entries = parse_sitemap(xml_text)

    synced = 0
    for lastmod, slug, url in entries:
        if synced >= args.limit:
            break
        target = ARTICLES_DIR / f"{slug}.md"
        if target.exists():
            continue
        try:
            html_text = fetch_text(url)
            title, md = convert_html_to_markdown(html_text, lastmod, slug, url)
            target.write_text(md, encoding="utf-8")
            print(f"[SYNCED] {lastmod} | {slug}.md | {title}")
            crosspost_devto(title, md, url)
            crosspost_hashnode(title, md, url)
            crosspost_telegraph(title, md)
            synced += 1
        except Exception as exc:
            print(f"[WARN] Failed to sync {url}: {exc}", file=sys.stderr)

    rebuild_indexes()
    print(f"Done. Synced {synced} new article(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
