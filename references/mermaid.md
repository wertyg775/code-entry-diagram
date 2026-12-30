# Typed trace v1

Use [example.json](example.json) as a focused example, not a source of facts for other projects. Inside `evaluate_alerts`, one `_CheckedLimitRules` supplies two fields to different calls. Both paths feed the `RuleExprInterpreter` constructor. The CLI takes a file or stdin and resolves source references against the current directory or `--root`.

## Data-flow evidence

`analyze` accepts the same options as `plan` and includes the plan. For example, run `analyze --mode entrypoint --entrypoint evaluate_alerts --scope src/core/rule_engine --lsp`. Use `plan` alone for reachability questions.

- Each body has its own IDs. `c1` identifies one call site, even for repeated calls on a single line. `v1` identifies a transformation in `flow.steps`. Prefix IDs with a body-specific name when building a combined trace.
- Each supplied argument has a `bindings` record: `arg` is the zero-based formal position, `expected` its declared type, and `value` the supplied reference. `omitted` distinguishes defaults from missing or uncertain arguments. Inspect `issue` before using a position. A method's `receiver` is separate.
- Start at `flow.returns` or a binding's `value`. Follow `from` to a call or step, or stop at `parameter`, `literal` or `unresolved`. Apply `path` to the referenced result, not the caller's return type. For example, `from: c3, path: [check_results]` selects the producer's field. A step's `inputs` explain transformations; `alternative` means possible values, not sequential calls.
- Use the target's own body for the next expansion. `result_type` and reference `type` can be inferred from operations. Compare them to declared signatures; unknown signatures, dynamic dispatch, unsupported expressions and ambiguous paths are not evidence of an exact binding. `dataclasses.replace` uses the supplied changes in call-site order, not a declaration of arbitrary keyword positions.
- This is static, intraprocedural analysis. Loops approximate zero or one pass. It does not simulate runtime aliasing, arbitrary mutation, exception timing or callback execution. Check `analysis_issue` for sites without a supported context. Review the source before turning evidence into renderable trace JSON.

## Traversal plans

Run `plan --mode subsystem --scope src/core/rule_engine --lsp` for a package. A literal package `__all__` selects exported functions, including tools. Otherwise module export lists and public top-level functions provide evidence. Pass repeated `--entrypoint` arguments to replace discovery, including methods or constructors. `function` and `entrypoint` require one root. `function` stops at direct calls. Other modes follow reachable implementations unless bounded by `--depth` (roots are depth zero).

The version 1 plan contains `entrypoints` with source evidence, ordered `expansions`, `boundaries`, source facts, diagnostics and `coverage`. Each `bodies[name].calls` item has one `action` and `reason`. `expand` opens an implementation once, `reference` reuses it or identifies a cycle, `leaf` records a constructor without a declared initializer, `boundary` stops at a contract, external import or requested scope, `unresolved` preserves uncertain targets, `excluded` identifies built-ins, and `truncated` marks a depth limit. `coverage.by_action` counts sites, not distinct functions or runtime invocations. Root bodies count towards `expanded_definitions` without requiring an incoming call.

A `dispatch` site has no fixed `target`. Its `dispatch.kind` distinguishes visitor dispatch from callback invocation. `dispatch.candidates` are possible handlers; never interpret them as an ordered list of calls. `conditional_expansions` includes handlers and helpers reachable only through these possibilities. `expanded_definitions` includes both expansion lists. Count each dispatch site once, not once per candidate. Report `dispatch_without_candidates` and `unexpanded_dispatch_targets` separately; the site's `unexpanded` map gives the reasons.

Bound callable aliases, classmethod construction and inherited method lookup identify declared targets, not runtime guarantees. Built-in receiver exclusions use standard stub definitions. Boundary evidence distinguishes definitions outside the indexed scope, declared external return types, and results of external factories whose runtime type is unknown. Inspect unresolved or ambiguous calls instead of classifying them by spelling.

A plan is not renderable trace JSON. Inspect arguments, field accesses and returns before creating data edges. Static coverage does not account for arbitrary dynamic dispatch or bodies that were not visited.

## Python extraction

`trace --lsp --entrypoint evaluate_alerts --scope src/core/rule_engine --depth 2` reads Python files without importing them. Paths are relative to `--root` (default: working directory). Use a qualified name such as `rule_evaluation.evaluate_alerts` to disambiguate. Depth zero includes the entrypoint body and direct callee signatures; each extra level adds one layer of bodies.

With `--lsp`, the CLI starts one `ty server` for the source root. Omit the flag for AST-only extraction. A requested server failure stops the command rather than silently dropping semantic evidence.

- `inferred_types` on assignments records server-reported types of unannotated local names. Keep these distinct from declared types.
- `lsp_definition` means a previously unresolved call now points to one indexed definition. The extractor follows that link within the depth limit. `candidates` are possible definitions, not a chosen target.
- `implementations` lists other in-scope methods the server reported for a declared receiver. It does not prove which implementation runs. Neither candidates nor alternative implementations are followed automatically.

- `definitions` maps qualified symbols to signatures and locations. Copy ordered parameter types into `args` in the trace. A constructor with no explicit initializer has `parameters: null`; inspect declared fields and verify generated or inherited signatures separately.
- `bodies` records call sites, argument expressions, assignments, returns and attribute accesses. Call order is syntactic, not a runtime trace. A `declared_receiver` resolves a method on an annotation, not the runtime implementation. A null `target` means no static link was established.
- Review `diagnostics` for files the parser could not read. Narrow the scope or select a compatible Python version as needed. Do not pass the facts document directly to `render`: build the sections and edges below.

## Source facts

- Set `version` to 1. Register the `entrypoint` and every callee under `functions`, keyed by unambiguous function name. Use qualified names to distinguish methods. Each function has ordered declared `args`, `returns`, and `source` (`relative/path:line` or `external` for an external boundary). Use `unresolved` for missing type evidence. Omit implicit receivers. Use an operation to clarify defaults or concrete types when necessary.
- Register fields used in extractions under `fields`, keyed by their declaring type, then field name. Values are declared field types. These declarations are supplied by the author, not discovered or type-checked against the code.
- Use plain single-line labels, not Markdown or Mermaid syntax. Keep call IDs short and unique across the document.

## Execution and relationships

- `sections` and their `calls` are ordered. The first section is `entrypoint`. Each call has an `id` and `fn` referring to a registered function. Use `operations` for important actions inside a call: Create, Wrap, Extract, Transform, Reuse.
- `handoff` continues the entrypoint and needs at least one `inputs` edge from a preceding section. Each edge names an earlier call ID in `from`, a zero-based receiving `arg`, and optionally a `path` of field names. Omit the path for a direct transfer. Use `via` to explain a source-backed type difference such as narrowing after a guard. Use a separate call for a real conversion. Do not add edges for independent caller inputs.
- `expansion` and `branch` take a `parent` call ID from a previous section. The callee of that call becomes the caller inside the section. A branch also requires a `when` condition. These relationships do not themselves pass a return value.

## Data-flow graphs

The entrypoint and its handoffs share a top-down graph. Function nodes end in `()`. A typed edge passes a result directly. A named result node exposes fields such as `.check_results` or identifies a terminal value. Numbers on edges are one-based argument positions, unlike the zero-based JSON index. Other parameter types, field types, transformations and long labels appear below the graph.

Keep all direct inputs in the trace. In a dense graph, when a producer also reaches the consumer through another call, the renderer shows the direct input below the graph as `argument ← producer() → type` instead of routing another arrow across the graph. This is still a separate input, not a value passed through the intermediate call.

Reuse one producer ID for all its consumers. Do not invent a dependency between unrelated calls. Give expansions and conditional branches separate sections only when their internals matter. Cross-graph transfers reference the corresponding graph numbers. The validator checks structure, references, field paths and argument positions against this trace and verifies local file and line bounds. The author remains responsible for source accuracy and the meaning of `via`.
