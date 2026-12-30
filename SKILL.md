---
name: typed-entrypoint-diagram
description: Deterministically map codebases from entrypoints using Mermaid call-graph diagrams and file:line reading indexes (Python and C), with optional typed data-flow traces for Python.
---

# Entrypoint Diagrams & Guided Reading

Explain unfamiliar subsystems and features by generating deterministic Mermaid diagrams and a `file:line` reading index directly from source code. Start at the requested entrypoint (or let the tool discover subsystem roots), then zoom into sub-stages smoothly rather than dumping an entire codebase into one graph.

## Primary workflow: Tier 1 deterministic `explain`

Run the CLI from the repository root. Set `SKILL_DIR` to this skill's absolute directory. Language is auto-detected from `--scope` (or pass `--lang python|c`).

```sh
# Python (fast AST baseline; add --lsp for semantic local-receiver resolution)
uv run --no-project --with jsonschema==4.23.0 --with ty==1.5.0 \
  python -B "$SKILL_DIR/scripts/trace.py" explain --scope "$SOURCE_DIR" --entrypoint "$SYMBOL" --lsp

# C (zero-build Tree-sitter extraction — works on raw checkouts like kernel/sched)
uv run --no-project --with jsonschema==4.23.0 --with tree-sitter==0.27.0 --with tree-sitter-c==0.24.2 \
  python -B "$SKILL_DIR/scripts/trace.py" explain --scope "$SOURCE_DIR" --entrypoint "$SYMBOL"
```

### Reading and zooming smoothly

1. **Choose the smallest `--scope` containing the subsystem** (for example, `kernel/sched` or `src/core/rule_engine`). Calls leaving `--scope` are clustered as external boundaries.
2. **Start with the default progressive view** (`--depth 2`, `--max-nodes 24`). Omit `--entrypoint` for subsystem root discovery, or pass `--mode function` for direct callees of a single function.
3. **Follow `[zoom]` and collapsed handles on demand.** When the user wants to inspect a truncated node or collapsed branch, re-run `explain --scope "$SOURCE_DIR" --entrypoint "$NEXT_SYMBOL"` (or pass `--all` / higher `--max-nodes` for one function's full neighborhood).
4. **Return generated Markdown unchanged.** Keep the Mermaid diagram, `Where to Read` table, `Boundaries & Collapsed`, `Unresolved & Diagnostics`, and `Coverage` summary intact. Do not hand-author Mermaid, invent missing edges, or repeat the diagram in prose.
5. **Stay epistemically honest.** Indirect dispatch (`class->pick_next_task`, callbacks, visitor hooks) shows *possible* targets with dashed edges, never guaranteed runtime calls. Surface unresolved sites and diagnostics rather than claiming completeness.

## Deep-dive workflow: Tier 2 typed data-flow traces (Python)

Use Tier 2 only when the user specifically asks to trace **object creation, field extraction, transformations, and argument-level provenance** inside a Python entrypoint or function:

1. Run `analyze --lsp` to extract intraprocedural argument bindings and value provenance:
   ```sh
   uv run --no-project --with jsonschema==4.23.0 --with ty==1.5.0 \
     python -B "$SKILL_DIR/scripts/trace.py" analyze --lsp --mode entrypoint --entrypoint "$SYMBOL" --scope "$SOURCE_DIR"
   ```
2. Follow [the trace guide](references/mermaid.md) and [schema](references/trace.schema.json) to build typed handoff JSON from source evidence. Keep declared parameter/return types separate from inferred values; link producers to exact receiving arguments; use `expansion` and `branch` sections rather than fabricating data edges between consecutive calls.
3. Validate and render via `render` (using stdin `-` or a temporary file outside the project):
   ```sh
   uv run --no-project --with jsonschema==4.23.0 \
     python -B "$SKILL_DIR/scripts/trace.py" render "$TRACE_JSON"
   ```
   Correct validation errors against source; never bypass validation or invent facts. If the tool cannot run, report the blocker directly.
