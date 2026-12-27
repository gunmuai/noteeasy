#!/usr/bin/env python3
"""One-command installer & MCP configuration generator for NoteEasy."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import configure_stdio_utf8

REPO_ROOT = Path(__file__).resolve().parent.parent

KNOWN_TARGETS = {
    "antigravity": Path.home() / ".gemini" / "config" / "skills" / "noteeasy",
    "claude": Path.home() / ".claude" / "skills" / "noteeasy",
    "codex": Path.home() / ".codex" / "skills" / "noteeasy",
}

IGNORE_PATTERNS = shutil.ignore_patterns(
    ".git",
    "__pycache__",
    "*.pyc",
    ".noteeasy_work",
    "output",
    "tmp",
)


def install_to_directory(dest: Path) -> dict:
    dest = dest.expanduser().resolve()
    if dest == REPO_ROOT.resolve():
        return {"target": str(dest), "status": "already_in_place"}
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(REPO_ROOT, dest, ignore=IGNORE_PATTERNS)
    return {"target": str(dest), "status": "installed"}


def build_mcp_config_snippet(base_dir: Path | None = None) -> dict:
    root = (base_dir or REPO_ROOT).resolve()
    return {
        "mcpServers": {
            "noteeasy": {
                "command": sys.executable,
                "args": [str(root / "scripts" / "mcp_server.py")],
            }
        }
    }


def main() -> int:
    configure_stdio_utf8()
    parser = argparse.ArgumentParser(description="Install NoteEasy skill globally or print ready-to-paste MCP config")
    parser.add_argument(
        "--target",
        choices=["antigravity", "claude", "codex", "custom"],
        help="Target Agent global skills directory",
    )
    parser.add_argument("--dest", help="Custom destination path when --target custom is used")
    parser.add_argument("--print-mcp", action="store_true", help="Print ready-to-paste MCP JSON config for Cherry Studio / Cursor / Cline")
    args = parser.parse_args()

    results: dict = {"ok": True}
    installed_root = REPO_ROOT

    if args.target:
        if args.target == "custom":
            if not args.dest:
                parser.error("--dest is required when --target custom is used")
            dest_path = Path(args.dest)
        else:
            dest_path = KNOWN_TARGETS[args.target]
        res = install_to_directory(dest_path)
        results["installation"] = res
        installed_root = Path(res["target"])

    if args.print_mcp or not args.target:
        results["mcp_config"] = build_mcp_config_snippet(installed_root)

    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
