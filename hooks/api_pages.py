"""Generate one API page per documented Software symbol.

``docs/api/api_data.json`` is produced by ``tools/build_api_data.py`` from a
local Software checkout. This hook expands it into Markdown pages under
``docs/api/generated/`` before MkDocs collects files, so the pages take part in
the normal build, navigation search and Pagefind index without being committed.
"""

from __future__ import annotations

import json
import re
import textwrap
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import quote

GENERATED = "api/generated"
ROOT = "../../../../"  # from /api/generated/<module>/<symbol>/ to the site root


def _write_if_changed(path: Path, content: str) -> None:
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _display(item: dict[str, Any]) -> str:
    return item["qualname"] if item["kind"] == "class" else item["qualname"] + "()"


SECTION_RE = re.compile(
    r"^(Args|Arguments|Parameters|Returns|Return|Raises|Notes|Yields|Attributes|Examples?):\s*$"
)


def _doc(item: dict[str, Any]) -> str:
    doc = textwrap.dedent(item.get("doc") or "").strip()
    doc = doc.replace("``", "`")
    # Docstrings often link to sibling docs (debugging.md, modules/mlp.md).
    # Those paths are meaningless from /api/generated/..., so keep the label
    # and drop the relative link target.
    doc = re.sub(r"\[([^\]]+)\]\(([^)]+\.md(?:#[^)]*)?)\)", r"\1", doc)

    # Flatten reST-ish indentation, bold common section labels, and keep
    # parameter/return directives readable.
    lines: list[str] = []
    for raw in doc.splitlines():
        line = raw.strip()
        if not line:
            lines.append("")
            continue
        if SECTION_RE.match(line):
            lines.append(f"**{line}**")
            continue
        if line.startswith((":param", ":return", ":rtype", ":raises")):
            lines.append(f"- `{line}`")
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _where(mention: dict[str, Any]) -> str:
    url = ROOT + mention["url"] if mention.get("url") else ROOT
    page = mention.get("page") or "文档"
    section = mention.get("section") or ""
    label = f"{page} › {section}" if section else page
    return f"[{label}]({url})"


def _page(item: dict[str, Any], module_items: list[dict[str, Any]], data: dict[str, Any]) -> str:
    source = data["source"]
    commit = source.get("commit") or "unknown"
    dirty = "（工作树含未提交改动）" if source.get("dirty") else ""
    kind = item["kind_label"]
    display = _display(item)

    parent_item = None
    if item["kind"] == "method":
        parent_item = next(
            (other for other in module_items if other["qualname"] == item.get("parent")),
            None,
        )

    lines = [
        f"# {display}",
        "",
        f"- **类型**：{kind}",
        f"- **模块**：`{item['module']}`",
        f"- **源码**：`{item['path']}:{item['line']}`",
        f"- **快照**：`{commit}`{dirty}",
    ]
    if parent_item:
        lines.append(f"- **所属类**：[`{parent_item['qualname']}`]({ROOT}{parent_item['api_url']})")

    lines += [
        "",
        "## 签名",
        "",
        "```python",
        item["signature"],
        "```",
        "",
        "## 说明",
        "",
    ]

    doc = _doc(item)
    if doc:
        lines += [doc, ""]
    else:
        lines += [
            '!!! note "源码暂无 docstring"',
            "    下面汇总文档里对这个符号的说明与使用位置。",
            "",
        ]

    mentions = item.get("mentions") or []
    lines += [
        "## 文档里的使用位置",
        "",
        "> 摘录自文档原文，行号和接口可能写于旧版本；以本页顶部列出的源码位置为准。",
        "",
    ]
    if mentions:
        for mention in mentions[:15]:
            snippet = re.sub(r"\s+", " ", mention.get("snippet") or "").strip()
            # Snippets come from Markdown prose and may contain relative
            # links that would resolve under /api/generated/. Keep the label.
            snippet = re.sub(r"!?\[([^\]]+)\]\([^)]+\)", r"\1", snippet)
            snippet = re.sub(r"`([^`]*)`", r"\1", snippet)
            snippet = snippet.replace("`", "").replace("**", "")
            snippet = re.sub(r"\s*\|\s*", " · ", snippet).strip(" ·")
            snippet = re.sub(r"^\s*(?:[-+>#]\s+)", "", snippet)
            if len(snippet) >= 200 and not snippet.endswith(("。", "；", ";", ".", "…")):
                snippet += "…"
            line = f"- {_where(mention)}"
            if snippet:
                line += f" — {snippet}"
            lines.append(line)
        if len(mentions) > 15:
            lines.append(f"- 其余 {len(mentions) - 15} 处见函数索引。")
    else:
        lines.append("文档中暂未找到明确提及。")

    class_methods = [
        other
        for other in module_items
        if item["kind"] == "class" and other.get("parent") == item["qualname"]
    ]
    peer_items = [other for other in module_items if other is not item][:8]
    same_name = item.get("same_name") or []

    if class_methods:
        lines += ["", "## 该类的方法", ""]
        for other in class_methods:
            lines.append(f"- [{_display(other)}]({ROOT}{other['api_url']})")

    if peer_items or same_name:
        lines += ["", "## 相关符号", ""]
        if peer_items:
            lines += ["同模块：", ""]
            for other in peer_items:
                lines.append(f"- [{_display(other)}]({ROOT}{other['api_url']})")
        if same_name:
            lines += ["", "同名定义：", ""]
            for other in same_name:
                lines.append(f"- [{other['qualname']}]({ROOT}{other['api_url']})")

    query = quote(item["name"])
    lines += [
        "",
        "---",
        f"[← API 索引](../../) · [函数索引]({ROOT}software/symbols/?q={query})",
        "",
    ]
    return "\n".join(lines)


def _index(data: dict[str, Any], by_module: dict[str, list[dict[str, Any]]]) -> str:
    source = data["source"]
    counts = data["counts"]
    commit = source.get("commit") or "unknown"
    dirty = "（工作树含未提交改动）" if source.get("dirty") else ""
    lines = [
        "# API 参考",
        "",
        f"> 由 `Software` 源码生成：commit `{commit}`{dirty}。共收录 **{counts['symbols']}** 个符号"
        f"（{counts['functions']} 个函数、{counts['methods']} 个方法、{counts['classes']} 个类），"
        f"其中 {counts['with_doc']} 个有 docstring。",
        "",
        "收录范围是文档中出现过、且能在 Software 源码中定位到的函数/类/方法。"
        "每个符号一个页面，包含签名、源码位置、docstring 和文档里的使用位置；"
        "没有 docstring 的符号会明确标注，并列出文档中的上下文。",
        "",
        "!!! tip \"按名字找函数\"",
        "    用[函数索引](../../software/symbols/)支持前缀/子串过滤；也可以直接使用站点搜索。",
        "",
        "## 按模块浏览",
        "",
    ]
    for module in sorted(by_module, key=str.casefold):
        items = sorted(by_module[module], key=lambda item: item["qualname"].casefold())
        lines.append(f'??? note "{module}（{len(items)}）"')
        for item in items:
            lines.append(f"    - [{_display(item)}](./{item['slug']}/)")
        lines.append("")

    lines += [
        "## 维护",
        "",
        "这些页面来自本地 `Software` 检出：修改源码或文档后，在仓库根目录运行",
        "",
        "```bash",
        "python3 tools/build_api_data.py --software ../Software",
        "```",
        "",
        "然后重新构建站点即可。`docs/api/api_data.json` 是唯一需要提交的文件，"
        "`docs/api/generated/` 由构建自动生成、不提交。",
        "",
    ]
    return "\n".join(lines)


def _generate(config: Any) -> None:
    docs_dir = Path(config["docs_dir"])
    data_path = docs_dir / "api" / "api_data.json"
    if not data_path.exists():
        return

    data = json.loads(data_path.read_text(encoding="utf-8"))
    out_dir = docs_dir / GENERATED
    out_dir.mkdir(parents=True, exist_ok=True)

    by_module: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in data.get("symbols") or []:
        by_module[item["module"]].append(item)

    expected: set[Path] = set()
    for module_items in by_module.values():
        for item in module_items:
            target = out_dir / f"{item['slug']}.md"
            _write_if_changed(target, _page(item, module_items, data))
            expected.add(target)

    index_path = out_dir / "index.md"
    _write_if_changed(index_path, _index(data, by_module))
    expected.add(index_path)

    # Drop pages for symbols that no longer exist in api_data.json.
    for stale in out_dir.rglob("*.md"):
        if stale not in expected:
            stale.unlink()
    for directory in sorted(
        [path for path in out_dir.rglob("*") if path.is_dir()],
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        if not any(directory.iterdir()):
            directory.rmdir()


def on_pre_build(config: Any) -> None:
    try:
        _generate(config)
    except Exception as exc:  # noqa: BLE001 - keep the site buildable
        import logging

        logging.getLogger("mkdocs.hooks.api_pages").warning("API pages failed: %s", exc)
