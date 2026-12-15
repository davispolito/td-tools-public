"""Check public API name coverage and local wiki links.

Run from any folder: python3 scripts/check_public_docs.py --write
Then verify: python3 scripts/check_public_docs.py
Name coverage supplements source review; it does not prove documentation
semantics, example correctness, or TouchDesigner behavior.
"""
from __future__ import annotations

import argparse
import ast
import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
PAGES = {
    "base": "API-BaseEXT", "callbacks": "API-Callbacks",
    "parhelper": "API-Parameters", "sequence": "API-Sequences",
    "clone_guard": "API-Clone-Guards", "config": "API-Config",
    "nonode": "API-NoNodeMixin", "params": "API-Parameter-Repair",
    "call_debug": "API-Call-Tracing", "stubs": "API-Typing-Stubs",
    "td_mock": "API-Offline-Mock", "devtools": "API-Devtools",
    "presets.mixin": "API-PresetMixin", "presets.library": "API-PresetLibrary",
    "presets.directory": "API-PresetLibrary", "presets.protocol": "API-Preset-Adapters",
}


def inventory() -> list[tuple[str, str, str]]:
    """Return module, public symbol, assigned page without importing TD code."""
    result = []
    for module, page in PAGES.items():
        path = ROOT / "src/td_tools" / (module.replace(".", "/") + ".py")
        tree = ast.parse(path.read_text())
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
                result.append((module, node.name, page))
            if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                result.append((module, node.name, page))
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if not member.name.startswith("_"):
                            result.append((module, node.name + "." + member.name, page))
                    elif isinstance(member, ast.ClassDef) and not member.name.startswith("_"):
                        result.append((module, node.name + "." + member.name, page))
    return sorted(set(result))


def coverage_text(rows: list[tuple[str, str, str]]) -> str:
    lines = ["# API coverage inventory", "",
        "Generated from public function and class definitions in `src/td_tools`.",
        "Constructors are documented with their class. Properties and public methods",
        "are listed below. Callback naming conventions, generated parameter properties,",
        "constants and protocol aliases are described on their module pages.", "",
        "This checks name coverage, not the accuracy of every explanation. The API",
        "reference distinguishes supported calls from advanced or maintainer helpers.",
        "Private definitions, imported names, package re-exports and upstream ExtUtils",
        "reference code are excluded from this definition inventory. The offline mock",
        "is included as test support and does not implement the TD runtime.", "",
        f"**{len(rows)} unique public definitions and methods.**", "",
        "Regenerate with `python3 scripts/check_public_docs.py --write` in the repo.", "",
        "| Module | Symbol | Reference |", "|---|---|---|"]
    for module, symbol, page in rows:
        lines.append(f"| `{module}` | `{symbol}` | [{page}]({page}) |")
    lines += ["", "## Additional public surfaces", "",
        "- [Package exports and callback decorators](API-Callbacks).",
        "- [Generated properties and lifecycle hooks](API-BaseEXT).",
        "- [Preset owner hooks and page parameters](API-PresetMixin).",
        "- [Protocol aliases and adapter helper functions](API-Preset-Adapters).",
        "- [Config state functions and errors](API-Config-State).",
        "- [Typing behavior and limits](API-Typing-Stubs).", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    rows = inventory()
    output = ROOT / "wiki/API-Coverage.md"
    expected = coverage_text(rows)
    if args.write:
        output.write_text(expected)
        assert output.read_text() == expected
    errors = []
    if not output.exists() or output.read_text() != expected:
        errors.append("API-Coverage.md is stale; run with --write")
    for module, symbol, page in rows:
        paths = [ROOT / "wiki" / (page + ".md")]
        if module == "config":
            paths.append(ROOT / "wiki/API-Config-State.md")
        text = "\n".join(p.read_text() for p in paths if p.exists())
        name = symbol.rsplit(".", 1)[-1]
        if not re.search(r"\b" + re.escape(name) + r"\b", text):
            errors.append(f"Missing API name: {module}.{symbol} in {page}")
    links = 0
    for path in (ROOT / "wiki").glob("*.md"):
        text = re.sub(r"```.*?```", "", path.read_text(), flags=re.S)
        for link in re.findall(r"(?<!!)\[[^\]]+\]\(([^)]+)\)", text):
            target = unquote(link.split("#", 1)[0])
            if not target or "://" in target or target.startswith("mailto:"):
                continue
            candidate = path.parent / target
            if not candidate.suffix:
                candidate = candidate.with_suffix(".md")
            links += 1
            if not candidate.exists():
                errors.append(f"Broken wiki link: {path.name} -> {link}")
    for error in errors:
        print(error)
    print(f"{len(rows)} API names; {links} local wiki links; {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
