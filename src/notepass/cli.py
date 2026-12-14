"""Search notes and opt into persistent project workflows for a trusted client."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import __version__
from ._core.context import VERSION, classify
from .library import Library
from .mcp import serve


def main(argv=None):
    parser = argparse.ArgumentParser(prog="notepass", description=__doc__, allow_abbrev=False)
    parser.add_argument("--version", action="version", version=f"NotePass {__version__} / engine {VERSION}")
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("demo", "search", "serve", "route"):
        cmd = commands.add_parser(action, allow_abbrev=False)
        if action in ("search", "serve"):
            cmd.add_argument("--notes", required=True, help="dedicated notes directory")
            cmd.add_argument("--project", help="one lowercase project slug")
        if action == "serve":
            cmd.add_argument("--state", help="opt in to workflow tools in this separate local directory")
            cmd.add_argument("--session", help="fixed session identifier for workflow mode")
        if action in ("demo", "search"):
            cmd.add_argument("--limit", type=int, choices=range(1, 6), default=3)
        if action == "demo":
            cmd.add_argument("query", nargs="?", default="launch checklist")
        elif action in ("search", "route"):
            cmd.add_argument("query")
    args = parser.parse_args(argv)
    try:
        if args.command == "route":
            if not 1 <= len(args.query) <= 2000:
                raise ValueError
            result = classify(args.query)
        else:
            library = (Library(Path(__file__).parent / "sample", "orchard")
                       if args.command == "demo" else Library(args.notes, args.project))
            if args.command == "serve":
                workflow = None
                if args.state is not None or args.session is not None:
                    if not args.state or not args.session:
                        raise ValueError
                    from .workflow import Workflow
                    workflow = Workflow(args.notes, args.project, args.state, args.session)
                serve(library, sys.stdin.buffer, sys.stdout.buffer, workflow)
                return 0
            result = library.search(args.query, args.limit)
        sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        return 0
    except (ValueError, OSError, sqlite3.Error, RuntimeError, RecursionError):
        print("Check your input, notes folder, UTF-8 encoding and SQLite FTS5 support.", file=sys.stderr)
        return 2
