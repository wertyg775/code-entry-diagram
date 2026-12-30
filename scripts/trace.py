import argparse
import json
import sys
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from adapters.protocol import DataFlowAdapter
from adapters.registry import detect_language, get_spec
from extraction.python.facts import extract
from ir.validation import validate
from jsonschema import ValidationError
from rendering.callgraph import DEFAULT_MAX_NODES, render_callgraph
from rendering.mermaid import render
from resolution.client import Client, LspError, session
from traversal.models import Mode, TraversalRequest
from traversal.planner import plan


def _open_lsp_session(
    root: Path,
    *,
    enabled: bool,
    command: tuple[str, ...] | None,
    encoding: str | None,
) -> AbstractContextManager[Client | None]:
    if not enabled:
        return nullcontext()

    if not command:
        raise ValueError("--lsp is not configured for this language")

    return session(root, *command, require_encoding=encoding)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract source facts or render deterministic entrypoint diagrams"
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    root_flags = argparse.ArgumentParser(add_help=False)
    root_flags.add_argument("--root", type=Path, default=Path.cwd(), help="source root")

    source_flags = argparse.ArgumentParser(add_help=False, parents=[root_flags])
    source_flags.add_argument(
        "--lsp", action="store_true", help="resolve symbols and types with a language server"
    )
    source_flags.add_argument(
        "--scope", type=Path, default=Path("."), help="directory under root to index"
    )

    planner_flags = argparse.ArgumentParser(add_help=False, parents=[source_flags])
    planner_flags.add_argument(
        "--lang",
        help="source language (auto-detected from --scope when omitted)",
    )
    planner_flags.add_argument("--mode", choices=list(Mode), required=True)
    planner_flags.add_argument(
        "--entrypoint",
        action="append",
        default=[],
        help="repeat to override subsystem discovery",
    )
    planner_flags.add_argument(
        "--depth", type=int, help="maximum body depth (default: unbounded except function mode)"
    )

    subcommands.add_parser(
        "plan", parents=[planner_flags], help="plan expansions and report call-site coverage"
    )
    subcommands.add_parser(
        "analyze",
        parents=[planner_flags],
        help="derive typed arguments, transformations and returns",
    )

    explain_parser = subcommands.add_parser(
        "explain",
        parents=[source_flags],
        help="deterministically render a call-graph map and reading index",
    )
    explain_parser.add_argument(
        "--lang",
        help="source language (auto-detected from --scope when omitted)",
    )
    explain_parser.add_argument(
        "--mode",
        choices=list(Mode),
        help="traversal scope (default: entrypoint if one --entrypoint is given, else subsystem)",
    )
    explain_parser.add_argument(
        "--entrypoint",
        action="append",
        default=[],
        help="entrypoint symbol(s); omit to discover subsystem roots",
    )
    explain_parser.add_argument(
        "--depth",
        type=int,
        help="maximum body depth (default: 2, or 0 for function mode)",
    )
    explain_parser.add_argument(
        "--max-nodes",
        type=int,
        default=DEFAULT_MAX_NODES,
        help=f"maximum in-scope Mermaid nodes before collapsing leaves (default: {DEFAULT_MAX_NODES})",
    )
    explain_parser.add_argument(
        "--all",
        action="store_true",
        help="render all reachable in-scope nodes without budget collapsing",
    )

    trace_parser = subcommands.add_parser(
        "trace", parents=[source_flags], help="extract Python AST facts"
    )
    trace_parser.add_argument("--entrypoint", required=True, help="unique or qualified symbol")
    trace_parser.add_argument(
        "--depth", type=int, default=2, help="callee body depth (entrypoint = 0)"
    )

    for command_name in ("validate", "render"):
        ir_parser = subcommands.add_parser(command_name, parents=[root_flags])
        ir_parser.add_argument("trace", help="JSON file or - for stdin")

    return parser


def _build_traversal_request(options: argparse.Namespace) -> TraversalRequest:
    if options.command != "explain":
        return TraversalRequest(Mode(options.mode), tuple(options.entrypoint), options.depth)

    if options.mode:
        mode = Mode(options.mode)
    elif len(options.entrypoint) == 1:
        mode = Mode.ENTRYPOINT
    else:
        mode = Mode.SUBSYSTEM

    depth = options.depth
    if depth is None and mode != Mode.FUNCTION:
        depth = 2

    return TraversalRequest(mode, tuple(options.entrypoint), depth)


def _run_planned_command(options: argparse.Namespace) -> str:
    root = options.root.resolve()
    language = options.lang or detect_language(root, options.scope)
    adapter_spec = get_spec(language)

    if options.command == "analyze" and not adapter_spec.supports_dataflow:
        raise ValueError(
            f"Typed data-flow analysis is not supported for '{adapter_spec.name}'; "
            "use explain or plan"
        )

    request = _build_traversal_request(options)
    lsp_context = _open_lsp_session(
        root,
        enabled=options.lsp,
        command=adapter_spec.lsp_command,
        encoding=adapter_spec.lsp_encoding,
    )

    with lsp_context as client:
        adapter = adapter_spec.create(
            root,
            options.scope,
            client,
            planning=True,
            collect_dataflow=(options.command == "analyze"),
        )
        roots = adapter.discover(request.entrypoints)
        planned = plan(adapter, request, roots)
        planned.update(language=adapter.language, diagnostics=adapter.diagnostics)

        if options.command == "analyze":
            assert isinstance(adapter, DataFlowAdapter)
            adapter.analyze_dataflow(planned)

    if options.command == "explain":
        return render_callgraph(planned, max_nodes=options.max_nodes, show_all=options.all)

    return json.dumps(planned, indent=2, ensure_ascii=False)


def _run_trace_command(options: argparse.Namespace) -> str:
    root = options.root.resolve()
    python_spec = get_spec("python")
    lsp_context = _open_lsp_session(
        root,
        enabled=options.lsp,
        command=python_spec.lsp_command,
        encoding=python_spec.lsp_encoding,
    )

    with lsp_context as client:
        facts = extract(root, options.scope, options.entrypoint, options.depth, client=client)

    return json.dumps(facts, indent=2, ensure_ascii=False)


def _run_ir_command(options: argparse.Namespace) -> str:
    if options.trace == "-":
        trace_data = json.load(sys.stdin)
    else:
        trace_data = json.loads(Path(options.trace).read_text(encoding="utf-8"))

    calls = validate(trace_data, options.root)
    if options.command == "render":
        return render(trace_data, calls)
    return "Valid trace"


def main() -> None:
    parser = _build_parser()
    options = parser.parse_args()

    try:
        if options.command in ("plan", "analyze", "explain"):
            output = _run_planned_command(options)
        elif options.command == "trace":
            output = _run_trace_command(options)
        else:
            output = _run_ir_command(options)
        print(output)
    except ValidationError as error:
        parser.error(f"{error.json_path}: {error.message}")
    except (ValueError, OSError, LspError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
