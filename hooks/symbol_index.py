"""Build a symbol index from the rendered documentation.

Runs after MkDocs has rendered the site, walks the generated HTML and collects
inline-code identifiers (functions, classes, constants, file paths) together
with the page, section anchor and a short context snippet. The result is
written next to docs/software/symbols.md as symbols.json and used by the
client-side filter on the 函数索引 page.

Only symbols that already appear in the documentation are indexed, so the
index never reveals more than the wiki itself.
"""

from __future__ import annotations

import json
import logging
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

log = logging.getLogger("mkdocs.hooks.symbol_index")

BLOCK_TAGS = {
    "p", "li", "td", "th", "dd", "dt", "blockquote", "div", "section",
    "table", "tr", "ul", "ol", "dl", "figure", "figcaption", "details",
    "summary", "h1", "h2", "h3", "h4", "h5", "h6",
}

# Plain identifiers (snake_case, dotted attrs, constants) and file paths.
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
PATH_RE = re.compile(r"^[A-Za-z0-9_.@$/-]+$")
FILE_RE = re.compile(
    r"\.(py|md|json|toml|ya?ml|txt|sh|cfg|ini|svg|png|jpe?g|pdf|docx?|"
    r"npz|hef|whl|deb|bat|ps1|mjs|js|css|html?)$",
    re.IGNORECASE,
)
URL_RE = re.compile(r"^[a-z]+://", re.IGNORECASE)


DUP_SUFFIX_RE = re.compile(r" [0-9]+(\.[^.]+)?$")


def _is_sync_duplicate(name: str) -> bool:
    """Conflict copies created by file-sync tools, e.g. ``notes 2.md``."""
    return bool(DUP_SUFFIX_RE.search(name))


def on_files(files: Any, config: Any) -> Any:
    """Keep sync conflict copies such as ``foo 2.md`` out of the built site."""
    removed = []
    for file in list(files):
        if _is_sync_duplicate(Path(file.src_path).name):
            files.remove(file)
            removed.append(file.src_path)
    if removed:
        log.info("symbol index: ignored %d sync conflict copies", len(removed))
    return files


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _kind(name: str) -> str:
    if FILE_RE.search(name):
        return "文件"
    if name.startswith("/api/"):
        return "接口"
    if "/" in name:
        return "路径"
    if re.fullmatch(r"[A-Z][A-Z0-9_]*", name) and len(name) >= 3:
        return "常量"
    if re.fullmatch(r"[A-Z][A-Za-z0-9]*", name):
        return "类/方法"
    if re.fullmatch(r"[a-z_][A-Za-z0-9_]*", name):
        return "函数"
    return "符号"


def _candidate(raw: str) -> str | None:
    token = raw.strip()
    # Normalize "func()", "func(args)", "func=value" and "path::func" to the
    # identifier itself, then drop ordinary prose/code snippets.
    token = token.split("(", 1)[0].split("=", 1)[0].split("::")[-1]
    token = token.strip().strip(".,;:")
    if not token or len(token) < 2 or len(token) > 80:
        return None
    if URL_RE.match(token) or "://" in token:
        return None
    if any(ch in token for ch in " \t\n\r<>{}[]\"'"):
        return None
    if not (IDENT_RE.fullmatch(token) or PATH_RE.fullmatch(token)):
        return None
    if not re.search(r"[A-Za-z]", token):
        return None
    # Keep the index focused on identifiers and paths: CLI flags, plain
    # English words and version strings add noise without helping lookups.
    if token.startswith("-") or re.match(r"^[vV]?\d", token):
        return None
    if token in {"True", "False", "None", "TODO", "TBD", "Args", "Returns", "Notes", "Examples"}:
        return None
    # Accept identifiers with separators, camelCase, PascalCase and ALL_CAPS.
    if not (
        any(ch in token for ch in "_./")
        or re.search(r"[a-z][A-Z]", token)
        or (token[0].isupper() and any(ch.islower() for ch in token))
        or token.isupper()
    ):
        return None
    return token


class ArticleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_article = False
        self.article_depth = 0
        self.pre_depth = 0
        self.heading_tag: str | None = None
        self.heading_id = ""
        self.heading_text = ""
        self.section = ""
        self.anchor = ""
        self.text_buf = ""
        self.tail_record: dict[str, str] | None = None
        self.tail_budget = 0
        self.code_buf: str | None = None
        self.title = ""
        self.in_title = False
        self.h1 = ""
        self.in_h1 = False
        self.records: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "h1" and not self.in_article:
            self.in_h1 = True
            self.h1 = ""
        if tag == "article" and "md-content__inner" in (data.get("class") or ""):
            self.in_article = True
            self.article_depth = 1
            return
        if not self.in_article:
            return
        if tag == "article":
            self.article_depth += 1
        if tag == "pre":
            self.pre_depth += 1
        if tag in {"h1", "h2", "h3", "h4"}:
            self.heading_tag = tag
            self.heading_id = data.get("id") or ""
            self.heading_text = ""
        if tag == "code" and self.pre_depth == 0:
            self.code_buf = ""
        if tag in BLOCK_TAGS:
            # A new paragraph / list item / table cell starts a fresh snippet;
            # otherwise snippets grow into the whole section and become noise.
            self.text_buf = ""
            self.tail_record = None
            self.tail_budget = 0

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if not self.in_article:
            return
        if tag == "code":
            token = _candidate(self.code_buf or "")
            if token:
                record = {
                    "name": token,
                    "section": self.section,
                    "anchor": self.anchor,
                    "snippet": _clean(self.text_buf)[-140:],
                }
                self.records.append(record)
                self.tail_record = record
                self.tail_budget = 120
            self.code_buf = None
            return
        if tag == "pre":
            self.pre_depth = max(0, self.pre_depth - 1)
        if tag in {"h1", "h2", "h3", "h4"} and self.heading_tag == tag:
            text = _clean(self.heading_text)
            if tag == "h1":
                if text and not self.h1:
                    self.h1 = text
            else:
                self.section = text
                self.anchor = self.heading_id
                self.text_buf = ""
            self.heading_tag = None
        if tag == "article":
            self.article_depth -= 1
            if self.article_depth <= 0:
                self.in_article = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title += data
        if self.in_h1 and not self.in_article:
            self.h1 += data
        if not self.in_article:
            return
        if self.code_buf is not None:
            self.code_buf += data
        if self.heading_tag:
            self.heading_text += data
        if self.pre_depth == 0:
            if self.tail_record is not None and self.tail_budget > 0:
                extra = _clean(data)[: self.tail_budget]
                if extra:
                    self.tail_record["snippet"] = (
                        self.tail_record["snippet"] + " " + extra
                    ).strip()[-240:]
                    self.tail_budget -= len(extra)
            self.text_buf = (self.text_buf + data)[-300:]


def _page_url(html_file: Path, site_dir: Path, use_directory_urls: bool) -> str:
    rel = html_file.relative_to(site_dir).as_posix()
    if not use_directory_urls:
        return "" if rel == "index.html" else rel[:-5] + ".html"
    if rel == "index.html":
        return ""
    if rel.endswith("/index.html"):
        return rel[: -len("index.html")]
    return rel[:-5] + "/"


def _symbol_index(config: Any) -> None:
    site_dir = Path(config["site_dir"]).resolve()
    out_dir = site_dir / "software" / "symbols"
    if not out_dir.exists():
        out_dir.mkdir(parents=True, exist_ok=True)

    api_primary: dict[str, str] = {}
    api_data = Path(config["docs_dir"]) / "api" / "api_data.json"
    if api_data.exists():
        try:
            api_primary = json.loads(api_data.read_text(encoding="utf-8")).get("primary", {})
        except json.JSONDecodeError:
            api_primary = {}

    use_directory_urls = bool(config.get("use_directory_urls", True))
    entries: dict[str, list[dict[str, str]]] = {}
    page_count = 0

    for html_file in sorted(site_dir.rglob("*.html")):
        rel = html_file.relative_to(site_dir).as_posix()
        if rel in {"404.html", "search/index.html", "software/symbols/index.html"}:
            continue
        if rel.startswith(("pagefind/", "api/generated/")):
            continue
        try:
            parser = ArticleParser()
            parser.feed(html_file.read_text(encoding="utf-8", errors="ignore"))
        except Exception as exc:  # noqa: BLE001 - one bad page must not break the build
            log.warning("symbol index: skip %s (%s)", rel, exc)
            continue

        page_count += 1
        url = _page_url(html_file, site_dir, use_directory_urls)
        title = _clean(parser.title.split(" - ")[0]) or _clean(parser.h1) or url
        seen: set[tuple[str, str]] = set()
        for record in parser.records:
            key = (record["name"], record["anchor"])
            if key in seen:
                continue
            seen.add(key)
            entries.setdefault(record["name"], []).append(
                {
                    "page": title,
                    "url": url,
                    "section": record["section"],
                    "anchor": record["anchor"],
                    "snippet": record["snippet"],
                }
            )

    symbols = []
    for name in sorted(entries, key=str.casefold):
        symbols.append(
            {
                "name": name,
                "kind": _kind(name),
                "api": api_primary.get(name, ""),
                "entries": sorted(
                    entries[name],
                    key=lambda item: (item["page"].casefold(), item["section"].casefold()),
                ),
            }
        )

    payload = {
        "page_count": page_count,
        "count": len(symbols),
        "symbols": symbols,
    }
    target = out_dir / "symbols.json"
    target.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    log.info("symbol index: %d symbols from %d pages", len(symbols), page_count)

    # The search and symbol pages themselves should not appear in full-text
    # results; they only contain UI chrome and example queries.
    for rel in ("search/index.html", "software/symbols/index.html"):
        page = site_dir / rel
        if not page.exists():
            continue
        html = page.read_text(encoding="utf-8")
        if "<body data-pagefind-ignore" not in html:
            html = html.replace("<body", "<body data-pagefind-ignore", 1)
        html = html.replace(
            '<article class="md-content__inner',
            '<article data-pagefind-ignore class="md-content__inner',
            1,
        )
        page.write_text(html, encoding="utf-8")
        log.info("symbol index: excluded %s from Pagefind", rel)


def on_post_build(config: Any) -> None:
    try:
        _symbol_index(config)
    except Exception as exc:  # noqa: BLE001 - indexing must not fail the site build
        log.warning("symbol index failed: %s", exc)
