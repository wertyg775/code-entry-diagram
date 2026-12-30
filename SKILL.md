---
name: typed-entrypoint-diagram
description: Explain functions, entrypoints and subsystems using typed Mermaid data-flow graphs. Plan reachable calls, track coverage and show where results split or converge.
---

# Typed Entrypoint Diagrams

Trace the lifecycle of data through the call graph. For each significant object, identify its producer, any transformation or extraction, and its consumer. Start at the requested entrypoint, or locate the public entrypoint of the named component. Treat inputs supplied by the caller as the trace boundary unless asked to go further.

## Follow the source

- Inspect signatures, constructors, return expressions, and call sites. Record producers before their consumers. Include relevant adapters, external calls, and callbacks; omit incidental built-ins.
- Show where an object is created, loaded, wrapped, extracted, transformed, or reused. Name the field that carries it. If a function takes a wrapper, show that wrapper on the call, not the nested value. Distinguish a new object from a reused one even when both have the same type.
- Use the actual function name and declared input types in parameter order, excluding implicit receivers. Preserve the source language's type syntax, including generics, unions, and optionality. Distinguish omitted defaults from supplied arguments.
- Keep declared parameter and return types separate from concrete values and narrowed types. For example, a caller may pass `list[TimestampValues]` to an `Iterable[TimestampValues]` parameter whose loop yields `TimestampValues`. Show all three roles when relevant. Never infer types from variable names. Label source-supported inferences and leave unknowns unresolved.

## Connect sections

- **Handoff:** Connect each producer to the exact consuming argument using `inputs`. A field path starts at the producer's return type. Reuse a single producer ID for all consumers. Keep collaborating calls together: the renderer merges the entrypoint and handoffs into one data-flow graph. Numbers on edges identify receiving argument positions, not execution order.
- **Expansion:** A section opens up a call already shown. Identify the parent section and call; do not present it as another invocation after the parent returns. Expand shared helpers once.
- **Branch:** A section follows a conditional path. Identify the originating call and trigger. Review `conditional_expansions` alongside `dispatch` sites. Show candidate visitor hooks and callbacks as alternatives, never as guaranteed calls. Report missing candidates and depth-limited handlers.

Arrows represent data dependencies only. Never link calls just because they are consecutive. Prefer a focused graph with real fan-out and fan-in over one diagram per invocation.

## Build and render the trace

Run the CLI from the source root. Set `SKILL_DIR` to this skill's absolute directory. Use temporary files outside the project or stdin (`-`) for trace data.

1. For Python, run `analyze --lsp` first with the smallest directory containing the component. Use `function` for direct calls only, `entrypoint` for a named walkthrough, and `subsystem` for a component. Omit `--entrypoint` for discovery or repeat it to supply exact subsystem roots. Use Python 3.11 or newer and the same root for analysis and rendering. For other languages inspect the source directly.
2. Follow the plan's expansions once across roots. Trace `bindings` and `flow.returns` back through `flow.steps` to actual producers. Preserve alternatives and review unresolved evidence, diagnostics and possible implementations against source. Use [the trace guide](references/mermaid.md) and [schema](references/trace.schema.json) to construct typed handoffs. Build a trace per root; link shared expansions by qualified name rather than explaining them twice. Do not infer data edges or execution order from traversal order.
3. Use `render` for normal requests. It validates before producing Markdown. Use `validate` alone to diagnose an existing trace. Correct errors against the source and retry; do not bypass validation or invent facts to make it pass.

```sh
uv run --no-project --with jsonschema==4.23.0 --with ty==1.5.0 python -B "$SKILL_DIR/scripts/trace.py" analyze --lsp --mode entrypoint --entrypoint "$SYMBOL" --scope "$SOURCE_DIR"
uv run --no-project --with jsonschema==4.23.0 python -B "$SKILL_DIR/scripts/trace.py" render "$TRACE_JSON"
```

Return generated diagrams unchanged. For subsystem requests, include root evidence and call-site coverage. Report unresolved, truncated or omitted paths and relevant diagnostics; never claim runtime completeness. Do not hand-author Mermaid, probe the renderer, or repeat diagrams in prose. If the tool cannot run, report the blocker.
