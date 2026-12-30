import argparse
import json
import sys
from contextlib import nullcontext
from pathlib import Path

from adapters.protocol import DataFlowAdapter
from adapters.registry import detect_language, get_spec
from extraction.python.facts import extract
from ir.validation import validate
from jsonschema import ValidationError
from rendering.mermaid import render
from resolution.client import LspError, session
from traversal.models import Mode, TraversalRequest
from traversal.planner import plan


def _open_lsp(root: Path, enabled: bool, command: tuple[str, ...] | None, encoding: str | None):
    if not enabled:
        return nullcontext()
    if not command:
        raise ValueError("--lsp is not configured for this language")
    return session(root, *command, require_encoding=encoding)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract source facts or process a typed trace"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", type=Path, default=Path.cwd(), help="source root")

    source = argparse.ArgumentParser(add_help=False, parents=[common])
    source.add_argument(
        "--lsp", action="store_true", help="resolve symbols and types with a language server"
    )
    source.add_argument(
        "--scope", type=Path, default=Path("."), help="directory under root to index"
    )
    planner = argparse.ArgumentParser(add_help=False, parents=[source])
    planner.add_argument(
        "--lang",
        help="source language (auto-detected from --scope when omitted)",
    )
    planner.add_argument("--mode", choices=list(Mode), required=True)
    planner.add_argument(
        "--entrypoint",
        action="append",
        default=[],
        help="repeat to override subsystem discovery",
    )
    planner.add_argument(
        "--depth", type=int, help="maximum body depth (default: unbounded except function mode)"
    )

    commands.add_parser(
        "plan", parents=[planner], help="plan expansions and report call-site coverage"
    )
    commands.add_parser(
        "analyze", parents=[planner], help="derive typed arguments, transformations and returns"
    )

    trace = commands.add_parser("trace", parents=[source], help="extract Python AST facts")
    trace.add_argument("--entrypoint", required=True, help="unique or qualified symbol")
    trace.add_argument(
        "--depth", type=int, default=2, help="callee body depth (entrypoint = 0)"
    )

    for command in ("validate", "render"):
        action = commands.add_parser(command, parents=[common])
        action.add_argument("trace", help="JSON file or - for stdin")

    options = parser.parse_args()
    try:
        if options.command in ("plan", "analyze"):
            root = options.root.resolve()
            language = options.lang or detect_language(root, options.scope)
            spec = get_spec(language)
            if options.command == "analyze" and not spec.supports_dataflow:
                raise ValueError(
                    f"Typed data-flow analysis is not supported for '{spec.name}'; use plan"
                )
            request = TraversalRequest(
                Mode(options.mode), tuple(options.entrypoint), options.depth
            )
            server = _open_lsp(root, options.lsp, spec.lsp_command, spec.lsp_encoding)
            with server as client:
                adapter = spec.create(
                    root,
                    options.scope,
                    client,
                    planning=True,
                    collect_dataflow=(options.command == "analyze"),
                )
                roots = adapter.discover(request.entrypoints)
                facts = plan(adapter, request, roots)
                facts.update(language=adapter.language, diagnostics=adapter.diagnostics)
                if options.command == "analyze":
                    assert isinstance(adapter, DataFlowAdapter)
                    adapter.analyze_dataflow(facts)
            print(json.dumps(facts, indent=2, ensure_ascii=False))
            return
        if options.command == "trace":
            root = options.root.resolve()
            spec = get_spec("python")
            server = _open_lsp(root, options.lsp, spec.lsp_command, spec.lsp_encoding)
            with server as client:
                facts = extract(
                    root, options.scope, options.entrypoint, options.depth, client=client
                )
            print(json.dumps(facts, indent=2, ensure_ascii=False))
            return
        if options.trace == "-":
            data = json.load(sys.stdin)
        else:
            data = json.loads(Path(options.trace).read_text(encoding="utf-8"))

        calls = validate(data, options.root)
        print(render(data, calls) if options.command == "render" else "Valid trace")
    except ValidationError as error:
        parser.error(f"{error.json_path}: {error.message}")
    except (ValueError, OSError, LspError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
