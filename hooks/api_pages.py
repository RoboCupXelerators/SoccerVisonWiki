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


def _doc_text(value: str) -> str:
    value = textwrap.dedent(value or "").strip()
    value = value.replace("``", "`")
    value = re.sub(r"\[([^\]]+)\]\(([^)]+\.md(?:#[^)]*)?)\)", r"\1", value)
    return value


def _md_text(value: str) -> str:
    """Keep docstring/doc text readable but avoid broken generated markup."""
    lines: list[str] = []
    for raw in _doc_text(value).splitlines():
        line = raw.strip()
        if not line:
            lines.append("")
            continue
        if re.match(r"^(Args|Arguments|Parameters|Returns|Return|Raises|Notes|Yields|Attributes|Examples?):\s*$", line):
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
    label = label.replace("[", r"\[").replace("]", r"\]")
    return f"[{label}]({url})"


def _plain_snippet(value: str) -> str:
    value = re.sub(r"\s+", " ", value or "").strip()
    value = re.sub(r"!?\[([^\]]+)\]\([^)]+\)", r"\1", value)
    value = re.sub(r"`([^`]*)`", r"\1", value)
    value = value.replace("`", "").replace("**", "")
    value = re.sub(r"\s*\|\s*", " · ", value).strip(" ·")
    value = re.sub(r"^\s*(?:[-+>#]\s+)", "", value)
    if len(value) >= 200 and not value.endswith(("。", "；", ";", ".", "…")):
        value += "…"
    return value


def _code_literal(value: str) -> str:
    return f"`{value}`" if value else "—"


def _param_line(param: dict[str, Any], descriptions: dict[str, str]) -> str:
    name = param["name"]
    base = name.lstrip("*")
    kind = param.get("kind") or ""
    annotation = param.get("annotation") or ""
    default = param.get("default") or ""
    pieces = [kind] if kind else []
    if annotation:
        pieces.append(f"`{annotation}`")
    if default:
        pieces.append(f"默认 `{default}`")
    head = f"**`{name}`**" + (f"（{'，'.join(pieces)}）" if pieces else "")
    desc = (descriptions.get(base) or descriptions.get(name) or "").strip()
    desc = re.sub(r"\[([^\]]+)\]\(([^)]+\.md(?:#[^)]*)?)\)", r"\1", desc)
    return f"- {head}：{desc or '—'}"


def _params_block(item: dict[str, Any]) -> list[str]:
    is_class = item["kind"] == "class"
    params = item.get("init_args") if is_class else item.get("args")
    params = params or []
    descriptions = item.get("params_doc") or {}
    title = "构造参数" if is_class else "参数"
    lines = [f"## {title}", ""]
    if not params:
        lines.append("无显式构造参数（使用无参构造）。" if is_class else "无参数。")
        return lines + [""]
    for param in params:
        lines.append(_param_line(param, descriptions))
    return lines + [""]


def _returns_block(item: dict[str, Any]) -> list[str]:
    if item["kind"] == "class":
        return [
            "## 返回",
            "",
            f"构造并返回 `{item['qualname']}` 实例。",
            "",
        ]
    annotation = item.get("returns_annotation") or ""
    desc = _md_text(item.get("returns_doc") or "")
    lines = ["## 返回", ""]
    if annotation:
        lines.append(f"返回类型：`{annotation}`。")
    else:
        lines.append("源码未标注返回类型。")
    if desc:
        lines += ["", desc]
    return lines + [""]


def _raises_block(item: dict[str, Any]) -> list[str]:
    raises = item.get("raises") or []
    if not raises:
        return []
    lines = ["## 异常", ""]
    for entry in raises:
        kind = entry.get("type") or "异常"
        desc = (entry.get("desc") or "").strip()
        lines.append(f"- `{kind}`：{desc or '—'}")
    return lines + [""]


def _notes_block(item: dict[str, Any]) -> list[str]:
    notes = _md_text(item.get("notes") or "")
    if not notes:
        return []
    return ["## 行为与注意事项", "", notes, ""]


def _required_names(params: list[dict[str, Any]]) -> list[str]:
    return [
        param["name"]
        for param in params or []
        if not param.get("default") and not param["name"].startswith("*")
    ]


def _call_example(item: dict[str, Any], module_items: list[dict[str, Any]]) -> list[str]:
    module = item.get("module") or ""
    importable = bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", module))
    class_name = item.get("parent") if item["kind"] == "method" else item["qualname"]
    parent_item = None
    if item["kind"] == "method":
        parent_item = next(
            (other for other in module_items if other["qualname"] == item.get("parent")),
            None,
        )
    init_args = (parent_item or {}).get("init_args") or item.get("init_args") or []
    init_required = _required_names(init_args)
    own_args = item.get("args") or []
    required = _required_names(own_args)
    required_s = ", ".join(required)
    if item["kind"] == "class":
        required = init_required
        required_s = ", ".join(required)
    elif item.get("is_property"):
        required = init_required
        required_s = ", ".join(required)
    elif item.get("is_static") or item.get("is_classmethod"):
        required = _required_names(own_args)
        required_s = ", ".join(required)
    else:
        required = _required_names(own_args)
        required_s = ", ".join(required)

    lines: list[str] = []
    await_prefix = "await " if item.get("is_async") else ""
    if item.get("visibility") == "私有":
        lines.append("# 私有符号，通常由模块内部调用")
    if item.get("is_async"):
        lines.append("# 异步函数，需要在 async 上下文中 await")

    if importable:
        if item["kind"] == "class":
            lines.append(f"from {module} import {class_name}")
        elif item["kind"] == "method":
            lines.append(f"from {module} import {class_name}")
        else:
            lines.append(f"from {module} import {item['name']}")
        lines.append("")

    if item["kind"] == "class":
        call = f"obj = {class_name}({required_s})"
        if required:
            lines.append(f"# 构造参数：{', '.join(required)}")
        lines.append(call)
    elif item.get("is_property"):
        if required:
            lines.append(f"# 构造参数：{', '.join(required)}")
        lines.append(f"obj = {class_name}({required_s})")
        lines.append(f"value = obj.{item['name']}")
    elif item.get("is_static") or item.get("is_classmethod"):
        if required:
            lines.append(f"# 需要参数：{', '.join(required)}")
        lines.append(f"result = {await_prefix}{class_name}.{item['name']}({required_s})")
    elif item["kind"] == "method":
        if init_required:
            lines.append(f"# 构造参数：{', '.join(init_required)}")
        lines.append(f"obj = {class_name}({', '.join(init_required)})")
        if item["name"] == "__init__":
            lines.append("# 直接构造该类即可")
        else:
            if required:
                lines.append(f"# 需要参数：{', '.join(required)}")
            lines.append(f"result = {await_prefix}obj.{item['name']}({required_s})")
    else:
        if required:
            lines.append(f"# 需要参数：{', '.join(required)}")
        lines.append(f"result = {await_prefix}{item['name']}({required_s})")

    if not importable:
        lines.insert(
            0,
            f"# 该符号位于脚本 {item['path']}，按脚本方式运行/导入；下面是调用骨架",
        )
    return [
        "## 调用方式",
        "",
        "```python",
        *lines,
        "```",
        "",
        "> 参数名是签名里的占位符；`result` 为示意变量，按实际返回值使用。",
        "",
    ]


def _usage_block(mentions: list[dict[str, Any]]) -> list[str]:
    if not mentions:
        return []
    lines = [f'??? note "文档里的使用位置（{len(mentions)} 处）"']
    lines.append("    > 摘录自文档原文，行号和接口可能写于旧版本；以本页顶部列出的源码位置为准。")
    lines.append("")
    for mention in mentions[:15]:
        snippet = _plain_snippet(mention.get("snippet") or "")
        line = f"- {_where(mention)}"
        if snippet:
            line += f" — {snippet}"
        lines.append("    " + line)
    if len(mentions) > 15:
        lines.append(f"    - 其余 {len(mentions) - 15} 处见函数索引。")
    return lines + [""]


def _page(item: dict[str, Any], module_items: list[dict[str, Any]], data: dict[str, Any]) -> str:
    source = item.get("source", data["source"])
    commit = source.get("commit") or "unknown"
    dirty = "（工作树含未提交改动）" if source.get("dirty") else ""
    kind = item["kind_label"]
    if item["kind"] == "method" and item.get("method_flavor"):
        kind += f"（{item['method_flavor']}）"
    display = _display(item)

    lines = [f"# {display}", ""]
    lines.append(f"- **类型**：{kind}")
    lines.append(f"- **可见性**：{item.get('visibility') or '公开'}")
    lines.append(f"- **模块**：`{item['module']}`")
    lines.append(f"- **源码**：`{item['path']}:{item['line']}`")
    lines.append(f"- **快照**：`{commit}`{dirty}")
    if item.get("decorators"):
        lines.append("- **装饰器**：" + "、".join(f"`@{dec}`" for dec in item["decorators"]))
    if item.get("is_async"):
        lines.append("- **异步**：是")

    parent_item = None
    if item["kind"] == "method":
        parent_item = next(
            (other for other in module_items if other["qualname"] == item.get("parent")),
            None,
        )
    if parent_item:
        lines.append(
            f"- **所属类**：[`{parent_item['qualname']}`]({ROOT}{parent_item['api_url']})"
        )

    lines += [
        "",
        "## 签名",
        "",
        "```python",
        item["signature"],
        "```",
        "",
    ]
    if item["kind"] == "method" and not item.get("is_static"):
        omitted = "`cls`" if item.get("is_classmethod") else "`self`"
        lines += [f"> 方法签名省略了 {omitted}。", ""]
    lines += [
        "## 说明",
        "",
    ]

    summary = _md_text(item.get("summary") or "")
    if summary:
        lines += [summary, ""]
    elif item.get("doc"):
        lines += [
            "!!! note \"docstring 没有独立摘要\"",
            "    下面按参数、返回和注意事项展开源码说明。",
            "",
        ]
    else:
        lines += [
            '!!! note "源码暂无 docstring"',
            "    本页根据签名、源码位置和文档中的使用上下文生成。",
            "",
        ]

    lines += _params_block(item)
    lines += _returns_block(item)
    lines += _raises_block(item)
    lines += _notes_block(item)
    if item["kind"] == "class":
        attributes = _md_text(item.get("attributes") or "")
        if attributes:
            lines += ["## 属性", "", attributes, ""]
    if item.get("bound_interface"):
        lines += ["## 调用方式", "", "请使用已经装配的对象（策略中的 `peripheral` 或已有 `Bits`），不要为了调用此接口重新构造硬件后端。参数和后端差异见[通信接口](/SoccerVisonWiki/software/modules/communication/)。", ""]
    else:
        lines += _call_example(item, module_items)

    if item["kind"] == "class":
        class_methods = [
            other
            for other in module_items
            if other.get("parent") == item["qualname"]
        ]
        if class_methods:
            lines += ["## 该类的方法", ""]
            for other in class_methods:
                lines.append(f"- [{_display(other)}]({ROOT}{other['api_url']})")
            lines.append("")

    lines += _usage_block(item.get("mentions") or [])

    peer_items = [other for other in module_items if other is not item][:8]
    same_name = item.get("same_name") or []
    if peer_items or same_name:
        lines += ["## 相关符号", ""]
        if peer_items:
            lines += ["同模块：", ""]
            for other in peer_items:
                lines.append(f"- [{_display(other)}]({ROOT}{other['api_url']})")
        if same_name:
            lines += ["", "同名定义：", ""]
            for other in same_name:
                lines.append(f"- [{other['qualname']}]({ROOT}{other['api_url']})")

    lines += [
        "",
        "---",
        f"[← API 索引](../../) · [函数索引]({ROOT}software/symbols/?q={quote(item['name'])})",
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
        f"> 基础 `Software` API 快照：commit `{commit}`{dirty}。共收录 **{counts['symbols']}** 个符号（部分接口单独更新，准确版本见各符号页面）"
        f"（{counts['functions']} 个函数、{counts['methods']} 个方法、{counts['classes']} 个类），"
        f"其中 {counts['with_doc']} 个有 docstring。",
        "",
        "收录范围是文档中出现过、且能在 Software 源码中定位到的函数/类/方法。"
        "每页先讲函数本身——签名、参数、返回、异常、行为注意事项和调用骨架——"
        "文档引用放在页尾的折叠区里。",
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
