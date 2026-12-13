#!/usr/bin/env python3
"""Generate per-function API metadata from a local Software checkout.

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

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")
FILE_RE = re.compile(r"\.(py|md|json|toml|ya?ml|txt|sh|cfg|ini)$", re.IGNORECASE)
INLINE_RE = re.compile(r"`([^`\n]{2,80})`")
HEADING_RE = re.compile(r"^(#{1,3})\s+(.*)$")
SKIP_DIRS = {"tests", "tools", "__pycache__", "ROS2_Nodes"}
SKIP_FILES = {"obit.new.py", "obit.updated.py", "main.py", "test.py", "raoqiutest.py", "team_pass_test.py"}
CORE_ORDER = ("LunaPre", "skills", "vision_utils", "mlp", "utils", "ReasonData")
KIND_LABEL = {"function": "函数", "method": "方法", "class": "类"}


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def page_url(md_file: Path, docs_dir: Path) -> str:
    rel = md_file.relative_to(docs_dir).with_suffix("").as_posix()
    if rel.endswith("/index") or rel == "index":
        rel = rel[: -len("/index")] if "/index" in rel else ""
    elif rel.endswith("/README"):
        rel = rel[: -len("/README")]
    return rel + "/" if rel else ""


def slugify(text: str) -> str:
    text = text.lower().replace("+", "-")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "symbol"


def module_slug(path: str) -> str:
    rel = path
    if rel.startswith("src/"):
        rel = rel[4:]
    rel = rel[:-3] if rel.endswith(".py") else rel
    return slugify(rel.replace("/", "-"))


def symbol_slug(path: str, qualname: str) -> str:
    return f"{module_slug(path)}/{slugify(qualname)}"


def collect_mentions(docs_dir: Path) -> dict[str, list[dict]]:
    mentions: dict[str, list[dict]] = {}
    for md in sorted(docs_dir.rglob("*.md")):
        rel = md.relative_to(docs_dir).as_posix()
        if rel.startswith("api/generated/") or " 2" in md.stem:
            continue
        if rel in {"search.md", "software/symbols.md"}:
            continue
        text = md.read_text(encoding="utf-8", errors="ignore")
        title = ""
        section = ""
        anchor = ""
        for line in text.splitlines():
            h = HEADING_RE.match(line)
            if h:
                level, heading = len(h.group(1)), clean(h.group(2))
                if level == 1 and not title:
                    title = heading
                elif level in (2, 3):
                    section = heading
                    anchor = ""
            for match in INLINE_RE.finditer(line):
                token = match.group(1).strip()
                token = token.split("(", 1)[0].split("=", 1)[0].split("::")[-1]
                token = token.strip().strip(".,;:")
                if not token or token.startswith("-") or "://" in token or " " in token:
                    continue
                if not (IDENT_RE.fullmatch(token) or FILE_RE.search(token)):
                    continue
                if len(token) < 2 or not re.search(r"[A-Za-z]", token):
                    continue
                if token in {"True", "False", "None", "TODO", "TBD", "Args", "Returns", "Notes", "Examples"}:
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
                if any((m["page"], m["section"]) == key for m in bucket):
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


def signature(node: ast.AST, qualname: str) -> str:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        return f"class {node.name}({bases}):" if bases else f"class {node.name}:"
    args = ast.unparse(node.args)
    ret = f" -> {ast.unparse(node.returns)}" if getattr(node, "returns", None) else ""
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    return f"{prefix} {node.name}({args}){ret}"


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

    defs = []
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
        for node, qualname, kind, parent in iter_defs(tree):
            tokens = [qualname, qualname.split(".")[-1]]
            hits = []
            seen = set()
            for token in tokens:
                for mention in mentions.get(token, []):
                    key = (mention["page"], mention["section"])
                    if key not in seen:
                        seen.add(key)
                        hits.append(mention)
            if not hits:
                continue
            doc = textwrap.dedent(ast.get_docstring(node) or "").strip()
            if not doc and len(hits) < 2:
                # Avoid a page that only repeats one passing mention and has
                # no source explanation.
                continue
            doc = doc.replace("``", "`")
            defs.append(
                {
                    "name": qualname.split(".")[-1],
                    "qualname": qualname,
                    "kind": kind,
                    "kind_label": KIND_LABEL[kind],
                    "parent": parent,
                    "module": module,
                    "path": rel,
                    "line": node.lineno,
                    "signature": signature(node, qualname),
                    "doc": doc,
                    "mentions": hits,
                    "slug": symbol_slug(rel, qualname),
                    "rank": rank(rel),
                }
            )

    # Prefer core modules when several definitions share a bare name.
    by_name: dict[str, list[dict]] = {}
    for item in defs:
        for key in {item["name"], item["qualname"]}:
            bucket = by_name.setdefault(key, [])
            if item not in bucket:
                bucket.append(item)
    for name, items in by_name.items():
        items.sort(key=lambda item: (item["rank"], len(item["path"]), item["path"]))

    primaries = {name: items[0] for name, items in by_name.items() if items}
    for item in defs:
        item["api_url"] = f"api/generated/{item['slug']}/"
        item["primary"] = primaries[item["name"]] is item
        peers = [other for other in by_name[item["name"]] if other is not item]
        item["same_name"] = [
            {
                "qualname": other["qualname"],
                "path": other["path"],
                "api_url": other["api_url"] if "api_url" in other else f"api/generated/{other['slug']}/",
            }
            for other in peers
        ]

    commit = "unknown"
    dirty = []
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(software), "rev-parse", "--short", "HEAD"], text=True
        ).strip()
        dirty = [
            line
            for line in subprocess.check_output(
                ["git", "-C", str(software), "status", "--porcelain"], text=True
            ).splitlines()
            if line.strip()
        ]
    except Exception:
        pass

    payload = {
        "source": {
            "repo": "Software",
            "commit": commit,
            "dirty": bool(dirty),
        },
        "counts": {
            "symbols": len(defs),
            "functions": sum(1 for item in defs if item["kind"] == "function"),
            "methods": sum(1 for item in defs if item["kind"] == "method"),
            "classes": sum(1 for item in defs if item["kind"] == "class"),
            "with_doc": sum(1 for item in defs if item["doc"].strip()),
        },
        "symbols": sorted(defs, key=lambda item: (item["module"], item["qualname"])),
        "primary": {
            name: f"api/generated/{items[0]['slug']}/" for name, items in by_name.items() if items
        },
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(
        "wrote", out,
        "| symbols", payload["counts"]["symbols"],
        "| with doc", payload["counts"]["with_doc"],
        "| size KB", round(out.stat().st_size / 1024),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
