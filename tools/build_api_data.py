#!/usr/bin/env python3
"""Generate per-symbol API metadata from a local Software checkout.

The wiki build only sees this repository, so the source-derived data is stored
in ``docs/api/api_data.json`` and turned into Markdown pages by
``hooks/api_pages.py`` during the MkDocs build.

Regenerate after Software changes::

    python3 tools/build_api_data.py --software ../Software
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
FILE_RE = re.compile(r"\.(py|md|json|toml|ya?ml|txt|sh|cfg|ini)$", re.IGNORECASE)
INLINE_RE = re.compile(r"`([^`\n]{2,80})`")
HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
SKIP_DIRS = {"tests", "tools", "__pycache__", "ROS2_Nodes"}
SKIP_FILES = {
    "obit.new.py",
    "obit.updated.py",
    "main.py",
    "test.py",
    "raoqiutest.py",
    "team_pass_test.py",
}
CORE_ORDER = ("LunaPre", "skills", "vision_utils", "mlp", "utils", "ReasonData")
STOP_TOKENS = {"True", "False", "None", "TODO", "TBD", "Args", "Returns", "Notes", "Examples"}
KIND_LABEL = {"function": "函数", "method": "方法", "class": "类"}

SECTION_KEYS = {
    "Args:": "args",
    "Arguments:": "args",
    "Parameters:": "args",
    "Params:": "args",
    "Returns:": "returns",
    "Return:": "returns",
    "Yields:": "returns",
    "Raises:": "raises",
    "Exceptions:": "raises",
    "Notes:": "notes",
    "Note:": "notes",
    "Examples:": "examples",
    "Example:": "examples",
    "Attributes:": "attributes",
}
ARG_LINE_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?\s*:\s*(.*)$")
REST_PARAM_RE = re.compile(r"^\s*:param\s+([^:]+):\s*(.*)$")
REST_RETURN_RE = re.compile(r"^\s*:returns?:\s*(.*)$")
REST_RAISE_RE = re.compile(r"^\s*:raises?\s+([^:]+):\s*(.*)$")


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def page_url(md_file: Path, docs_dir: Path) -> str:
    rel = md_file.relative_to(docs_dir).with_suffix("").as_posix()
    if rel.endswith("/index"):
        rel = rel[: -len("/index")]
    elif rel == "index":
        rel = ""
    elif rel.endswith("/README"):
        rel = rel[: -len("/README")]
    return rel + "/" if rel else ""


def slugify(text: str) -> str:
    text = text.lower().replace("+", "-")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "symbol"


def module_slug(path: str) -> str:
    rel = path[4:] if path.startswith("src/") else path
    rel = rel[:-3] if rel.endswith(".py") else rel
    return slugify(rel.replace("/", "-"))


def symbol_slug(path: str, qualname: str) -> str:
    return f"{module_slug(path)}/{slugify(qualname)}"


def _section_text(lines: list[str]) -> str:
    return "\n".join(lines).strip()


def parse_doc(raw: str) -> dict[str, Any]:
    raw = textwrap.dedent(raw or "").strip()
    result: dict[str, Any] = {
        "doc": raw,
        "summary": "",
        "params": {},
        "types": {},
        "returns": "",
        "returns_type": "",
        "raises": [],
        "notes": "",
        "examples": "",
        "attributes": "",
    }
    if not raw:
        return result

    lines = raw.splitlines()
    summary: list[str] = []
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        key = SECTION_KEYS.get(line.strip())
        if key:
            current = key
            sections.setdefault(key, [])
            continue
        if current:
            sections[current].append(line)
        else:
            summary.append(line)

    params: dict[str, str] = {}
    types: dict[str, str] = {}
    for line in sections.get("args", []):
        match = ARG_LINE_RE.match(line)
        if match:
            name = match.group(1)
            if match.group(2):
                types[name] = match.group(2).strip()
            params[name] = match.group(3).strip()
        elif line.strip() and params:
            last = next(reversed(params))
            params[last] = (params[last] + " " + line.strip()).strip()

    returns = _section_text(sections.get("returns", []))
    returns_type = ""
    match = re.match(
        r"^([A-Za-z_][A-Za-z0-9_.\[\]|, ()]{0,80}?):\s+(.+)$",
        returns,
        re.DOTALL,
    )
    if match and re.search(r"[\[\]|.]|^(None|bool|int|float|str|list|dict|tuple|set)$", match.group(1)):
        returns_type = match.group(1).strip()
        returns = match.group(2).strip()
    notes = _section_text(sections.get("notes", []))
    examples = _section_text(sections.get("examples", []))
    attributes = _section_text(sections.get("attributes", []))
    raises: list[dict[str, str]] = []
    for line in sections.get("raises", []):
        match = re.match(r"^\s*([A-Za-z_][\w.]*)\s*:\s*(.*)$", line)
        if match:
            raises.append({"type": match.group(1), "desc": match.group(2).strip()})
        elif line.strip() and raises:
            raises[-1]["desc"] = (raises[-1]["desc"] + " " + line.strip()).strip()

    # reST-style directives can coexist with Google-style sections.
    for line in lines:
        match = REST_PARAM_RE.match(line)
        if match:
            name = match.group(1).strip()
            params.setdefault(name, match.group(2).strip())
            continue
        match = REST_RETURN_RE.match(line)
        if match and not returns:
            returns = match.group(1).strip()
            continue
        match = REST_RAISE_RE.match(line)
        if match:
            raises.append({"type": match.group(1).strip(), "desc": match.group(2).strip()})

    result.update(
        {
            "summary": _section_text(summary),
            "params": params,
            "types": types,
            "returns": returns,
            "returns_type": returns_type,
            "raises": raises,
            "notes": notes,
            "examples": examples,
            "attributes": attributes,
        }
    )
    return result


def _decorators(node: ast.AST) -> list[str]:
    return [ast.unparse(dec) for dec in getattr(node, "decorator_list", [])]


def _decorator_name(expr: str) -> str:
    return re.split(r"[.(]", expr, maxsplit=1)[0]


def _method_flavor(decorators: list[str]) -> str:
    names = {_decorator_name(dec) for dec in decorators}
    if "staticmethod" in names:
        return "静态方法"
    if "classmethod" in names:
        return "类方法"
    if "property" in names:
        return "属性"
    return "实例方法"


def parameter_info(node: ast.AST, *, skip_first: bool = False) -> list[dict[str, str]]:
    args = node.args
    positional = list(args.posonlyargs) + list(args.args)
    defaults: list[str | None] = [None] * (len(positional) - len(args.defaults))
    defaults += [ast.unparse(default) for default in args.defaults]

    result: list[dict[str, str]] = []
    for index, (arg, default) in enumerate(zip(positional, defaults)):
        if skip_first and index == 0 and arg.arg in {"self", "cls"}:
            continue
        result.append(
            {
                "name": arg.arg,
                "kind": "仅位置" if index < len(args.posonlyargs) else "位置/关键字",
                "annotation": ast.unparse(arg.annotation) if arg.annotation else "",
                "default": default or "",
            }
        )
    if args.vararg:
        result.append(
            {
                "name": "*" + args.vararg.arg,
                "kind": "可变位置",
                "annotation": ast.unparse(args.vararg.annotation) if args.vararg.annotation else "",
                "default": "",
            }
        )
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        result.append(
            {
                "name": arg.arg,
                "kind": "仅关键字",
                "annotation": ast.unparse(arg.annotation) if arg.annotation else "",
                "default": ast.unparse(default) if default is not None else "",
            }
        )
    if args.kwarg:
        result.append(
            {
                "name": "**" + args.kwarg.arg,
                "kind": "可变关键字",
                "annotation": ast.unparse(args.kwarg.annotation) if args.kwarg.annotation else "",
                "default": "",
            }
        )
    return result


def signature(node: ast.AST) -> str:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(base) for base in node.bases)
        return f"class {node.name}({bases}):" if bases else f"class {node.name}:"
    args = ast.unparse(node.args)
    ret = f" -> {ast.unparse(node.returns)}" if getattr(node, "returns", None) else ""
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    return f"{prefix} {node.name}({args}){ret}"


def build_signature(
    node: ast.AST,
    kind: str,
    params: list[dict[str, str]],
    returns_annotation: str,
) -> str:
    if kind == "class":
        bases = ", ".join(ast.unparse(base) for base in node.bases)
        return f"class {node.name}({bases}):" if bases else f"class {node.name}:"
    parts: list[str] = []
    pos_only = [param["name"] for param in params if param["kind"] == "仅位置"]
    varargs = any(
        param["name"].startswith("*") and not param["name"].startswith("**")
        for param in params
    )
    kwonly_started = False
    for param in params:
        if param["kind"] == "仅关键字" and not varargs and not kwonly_started:
            parts.append("*")
            kwonly_started = True
        token = param["name"]
        if param["annotation"]:
            token += f": {param['annotation']}"
        if param["default"]:
            token += f" = {param['default']}"
        parts.append(token)
        if pos_only and param["name"] == pos_only[-1] and param["kind"] == "仅位置":
            parts.append("/")
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    ret = f" -> {returns_annotation}" if returns_annotation else ""
    return f"{prefix} {node.name}({', '.join(parts)}){ret}"


def iter_defs(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            yield node, node.name, "class", None
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if child.name.startswith("__") and child.name not in {"__init__", "__call__"}:
                        continue
                    yield child, f"{node.name}.{child.name}", "method", node.name
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node, node.name, "function", None


def collect_mentions(docs_dir: Path) -> dict[str, list[dict[str, str]]]:
    mentions: dict[str, list[dict[str, str]]] = {}
    for md in sorted(docs_dir.rglob("*.md")):
        rel = md.relative_to(docs_dir).as_posix()
        if rel.startswith("api/generated/") or " 2" in md.stem:
            continue
        if rel in {"search.md", "software/symbols.md"}:
            continue
        text = md.read_text(encoding="utf-8", errors="ignore")
        title = ""
        section = ""
        for line in text.splitlines():
            heading = HEADING_RE.match(line)
            if heading:
                level, text_heading = len(heading.group(1)), clean(heading.group(2))
                if level == 1 and not title:
                    title = text_heading
                elif level in (2, 3):
                    section = text_heading
            for match in INLINE_RE.finditer(line):
                token = match.group(1).strip()
                token = token.split("(", 1)[0].split("=", 1)[0].split("::")[-1].strip().strip(".,;:")
                if not token or token.startswith("-") or "://" in token or " " in token:
                    continue
                if not (IDENT_RE.fullmatch(token) or FILE_RE.search(token)):
                    continue
                if len(token) < 2 or not re.search(r"[A-Za-z]", token) or token in STOP_TOKENS:
                    continue
                if not (
                    any(ch in token for ch in "_./")
                    or re.search(r"[a-z][A-Z]", token)
                    or (token[0].isupper() and any(ch.islower() for ch in token))
                    or token.isupper()
                ):
                    continue
                context = clean(line)[:220]
                bucket = mentions.setdefault(token, [])
                key = (title, section)
                if any((item["page"], item["section"]) == key for item in bucket):
                    continue
                bucket.append(
                    {
                        "page": title or rel,
                        "url": page_url(md, docs_dir),
                        "section": section,
                        "snippet": context,
                    }
                )
    return mentions


def rank(path: str) -> int:
    for index, part in enumerate(CORE_ORDER):
        if f"/{part}/" in path:
            return index
    return len(CORE_ORDER)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--software", default="../Software", help="path to the Software checkout")
    parser.add_argument("--docs", default="docs", help="docs directory")
    parser.add_argument("--out", default="docs/api/api_data.json", help="output metadata file")
    args = parser.parse_args()

    software = Path(args.software).resolve()
    docs_dir = Path(args.docs).resolve()
    source = software / "src"
    if not source.exists():
        print(f"Software source not found: {source}", file=sys.stderr)
        return 2

    mentions = collect_mentions(docs_dir)
    print(f"mentions: {len(mentions)} symbols")

    defs: list[dict[str, Any]] = []
    for py in sorted(source.rglob("*.py")):
        rel = py.relative_to(software).as_posix()
        if any(part in SKIP_DIRS for part in py.parts) or py.name in SKIP_FILES:
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue

        module = rel[4:] if rel.startswith("src/") else rel
        module = module[:-3].replace("/", ".")
        if module.endswith(".__init__"):
            module = module[: -len(".__init__")]

        for node, qualname, kind, parent in iter_defs(tree):
            # Docs often write a short public helper as ``strategy_trace.tick``.
            # The unqualified token is filtered as a plain lowercase word by
            # collect_mentions(), so also look up the module-qualified spelling
            # (for methods: module.Class.method).
            tokens = [qualname, qualname.split(".")[-1], f"{module}.{qualname}"]
            hits: list[dict[str, str]] = []
            seen: set[tuple[str, str]] = set()
            for token in tokens:
                for mention in mentions.get(token, []):
                    key = (mention["page"], mention["section"])
                    if key not in seen:
                        seen.add(key)
                        hits.append(mention)

            if not hits:
                continue
            doc_info = parse_doc(ast.get_docstring(node) or "")
            if not doc_info["doc"] and len(hits) < 2:
                continue

            decorators = _decorators(node)
            is_static = "staticmethod" in {_decorator_name(dec) for dec in decorators}
            is_classmethod = "classmethod" in {_decorator_name(dec) for dec in decorators}
            is_property = "property" in {_decorator_name(dec) for dec in decorators}
            is_method = kind == "method"
            skip_first = is_method and not is_static
            params = parameter_info(node, skip_first=skip_first) if kind != "class" else []
            for param in params:
                if not param["annotation"]:
                    param["annotation"] = doc_info["types"].get(param["name"].lstrip("*"), "")
            init_params: list[dict[str, str]] = []
            if kind == "class":
                init = next(
                    (
                        child
                        for child in node.body
                        if isinstance(child, ast.FunctionDef) and child.name == "__init__"
                    ),
                    None,
                )
                if init is not None:
                    init_params = parameter_info(init, skip_first=True)

            is_async = isinstance(node, ast.AsyncFunctionDef) or (
                kind == "method"
                and isinstance(node, ast.AsyncFunctionDef)
            )
            returns_annotation = doc_info.get("returns_type", "")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns:
                returns_annotation = ast.unparse(node.returns)

            defs.append(
                {
                    "name": qualname.split(".")[-1],
                    "qualname": qualname,
                    "kind": kind,
                    "kind_label": KIND_LABEL[kind],
                    "method_flavor": _method_flavor(decorators) if is_method else "",
                    "parent": parent,
                    "module": module,
                    "path": rel,
                    "line": node.lineno,
                    "signature": build_signature(node, kind, params, returns_annotation),
                    "decorators": decorators,
                    "is_async": is_async,
                    "is_property": is_property,
                    "is_static": is_static,
                    "is_classmethod": is_classmethod,
                    "visibility": "私有"
                    if qualname.split(".")[-1].startswith("_")
                    and qualname.split(".")[-1] not in {"__init__", "__call__"}
                    else "公开",
                    "args": params,
                    "init_args": init_params,
                    "returns_annotation": returns_annotation,
                    "doc": doc_info["doc"],
                    "summary": doc_info["summary"],
                    "params_doc": doc_info["params"],
                    "returns_doc": doc_info["returns"],
                    "raises": doc_info["raises"],
                    "notes": doc_info["notes"],
                    "examples": doc_info["examples"],
                    "attributes": doc_info["attributes"],
                    "mentions": hits,
                    "slug": symbol_slug(rel, qualname),
                    "rank": rank(rel),
                }
            )

    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in defs:
        for key in {item["name"], item["qualname"]}:
            bucket = by_name.setdefault(key, [])
            if item not in bucket:
                bucket.append(item)
    for items in by_name.values():
        items.sort(key=lambda item: (item["rank"], len(item["path"]), item["path"]))

    for item in defs:
        item["api_url"] = f"api/generated/{item['slug']}/"

    for item in defs:
        item["primary"] = by_name[item["name"]][0] is item
        peers = [other for other in by_name[item["name"]] if other is not item]
        item["same_name"] = [
            {
                "qualname": other["qualname"],
                "path": other["path"],
                "api_url": other["api_url"],
            }
            for other in peers
        ]

    commit = "unknown"
    dirty = False
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(software), "rev-parse", "--short", "HEAD"], text=True
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", str(software), "status", "--porcelain"], text=True
            ).strip()
        )
    except Exception:
        pass

    payload = {
        "source": {"repo": "Software", "commit": commit, "dirty": dirty},
        "counts": {
            "symbols": len(defs),
            "functions": sum(1 for item in defs if item["kind"] == "function"),
            "methods": sum(1 for item in defs if item["kind"] == "method"),
            "classes": sum(1 for item in defs if item["kind"] == "class"),
            "with_doc": sum(1 for item in defs if item["doc"].strip()),
        },
        "symbols": sorted(defs, key=lambda item: (item["module"], item["qualname"])),
        "primary": {
            name: items[0]["api_url"] for name, items in by_name.items() if items
        },
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(
        "wrote",
        out,
        "| symbols",
        payload["counts"]["symbols"],
        "| with doc",
        payload["counts"]["with_doc"],
        "| size KB",
        round(out.stat().st_size / 1024),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
