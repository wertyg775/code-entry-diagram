# Milestone 5.5 — Analysis storage and selective retrieval

**Status:** Proposed. Implement after Milestone 5 and before Milestone 6. This is a specification, not a description of commands already available.

## Objective

The agent should query the analysis, not consume the analysis. Keep complete machine-readable evidence on disk. Return only enough information to decide what to inspect next or explain the requested slice. Increasing subsystem size must not make the default response grow without bound.

A measured Python `rule_engine` subsystem analysis contained 81 bodies, 438 call sites and 687 supplied arguments. The formatted JSON was 1,031,194 bytes; minifying it still left 553,365 bytes. One `evaluate_alerts` body was 20,618 bytes; entrypoints, coverage and diagnostics together were 1,579 bytes. These are motivating observations, not fixture expectations or token counts.

## Scope and ownership

Implement this in the user-level `typed-entrypoint-diagram` skill, not the project being analyzed. Paths below are relative to the skill directory. Run the CLI from the source root. Use Python 3.11+, `uv`, and standard-library `sqlite3`. Do not add a database server, daemon, vector index, model dependency or third-party storage library.

Milestone 5 already supplies the evidence. Read `scripts/trace.py`, `scripts/traversal/planner.py`, `scripts/traversal/coverage.py`, `scripts/extraction/python/dataflow.py`, `scripts/analysis/provenance.py` and `references/mermaid.md` before changing it. Preserve the current separation between declared signatures, inferred values, possible dispatch targets and unresolved evidence.

Deliver these capabilities together:

- Local persistence of the complete analysis with an immutable analysis ID.
- Source-change invalidation and safe reuse across CLI invocations.
- Entrypoint, coverage, diagnostic, unresolved-site and symbol queries.
- Indexed forward consumer and backward producer/provenance queries.
- Bounded call subgraphs, distinct from value provenance.
- Deterministic pagination and configurable hard output budgets.
- A Python reader API that Milestone 6 can use without sending the analysis through the agent.

**Not in scope:** new language adapters, improving the resolver, executing analyzed code, changing traversal policy, synthesizing missing data-flow edges, generating renderable trace IR, `explain`, sequence diagrams, or automatic Mermaid layout changes. Do not implement `render --id` in this milestone. Milestone 6 will consume the reader, construct and validate trace IR, and invoke the existing renderer.

## User-facing workflow

The examples use `$SKILL_DIR/scripts/trace.py` as the CLI. In the existing `uv run` invocation keep the skill's pinned dependencies; `ty` is required only when building with `--lsp`. `ID` is the actual `id` returned by `analyze`, not a symbol or a database path.

```sh
uv run --no-project --with jsonschema==4.23.0 --with ty==1.5.0 python -B "$SKILL_DIR/scripts/trace.py" analyze --mode subsystem --scope src/core/rule_engine --lsp
```

For brevity, `trace.py` below denotes the same script invoked through `uv run`.

```sh
trace.py query --id "$ID" --summary
trace.py query --id "$ID" --entrypoints
trace.py query --id "$ID" --function evaluate_alerts
trace.py query --id "$ID" --function evaluate_alerts --site c4
trace.py query --id "$ID" --provenance EquipmentContext --within evaluate_alerts --depth 2
trace.py query --id "$ID" --consumers _CheckedLimitRules --within evaluate_alerts --depth 2
trace.py query --id "$ID" --subgraph evaluate_alerts --depth 1
trace.py query --id "$ID" --unresolved
trace.py query --id "$ID" --diagnostics
```

### `analyze` contract

Retain `--root`, `--scope`, `--mode`, repeated `--entrypoint`, `--depth` and `--lsp` semantics. In particular `function`, `entrypoint` and `subsystem` still select the same bodies as before. Traversal depth controls **what is analyzed**, not how much the agent sees.

Change default stdout from the complete Milestone 5 JSON to one compact JSON summary. Persist the full result before returning its ID. Add `--full` as the explicit opt-in for the existing complete JSON shape on stdout, including the same `definitions`, `bodies`, `flow`, diagnostics and coverage. Do not wrap the full document in the summary envelope. Full export is the only unbounded output and must not be used by the default skill workflow. Reject `--full` combined with summary budget flags. Leave `trace`, `plan`, `validate` and `render` contracts unchanged.

Default summary fields: `id`, `mode`, root-relative `scope`, `language`, `lsp`, requested traversal `depth`, `cache` (`hit` or `built`), `entrypoint_count`, bounded `entrypoints` with qualified names and discovery evidence, the existing `coverage` object, `diagnostic_count`, and pagination metadata. Do not inline bodies, full signatures, transformation records, full diagnostics or unresolved call lists. Prioritize the ID and counts if the list needs pagination. Continue a summary's entrypoint list with `query --entrypoints`.

### `query` contract

Require `--id`, accept `--root` with the same default as `analyze`, and require exactly one primary selector. A query reads a complete, fresh snapshot only. It must not re-run AST extraction, start `ty`, perform discovery, construct an entire analysis document in memory or silently switch to a different ID.

| Primary selector | Evidence returned |
| --- | --- |
| `--summary` | Snapshot settings, entrypoint and diagnostic counts, coverage, bounded root preview. |
| `--entrypoints` | Qualified root, selection reason, evidence location and declared signature. |
| `--diagnostics` | Recorded source and analysis diagnostics, with location and owning symbol when known. |
| `--unresolved` | Unresolved sites, ambiguous candidates, dynamic dispatch without known candidates, and dispatch targets not expanded. Include kind, caller, site ID, callee expression, location and reason. Distinguish these categories rather than adding them to the planner's unresolved count. |
| `--function SYMBOL` | Definition location and signature, direct or conditional reachability, compact return references, and site rows containing ID, location, callee, target, action, reason and result type. Do not inline all binding or step records. A signature-only boundary reports its reason instead of an empty implementation. |
| `--function SYMBOL --site ID` | One call and its receiver, supplied bindings in source order, omitted arguments, expected types, value references, resolution evidence and issues. Page long argument lists. The ID is local to this body. |
| `--provenance VALUE` | Starting value or values, producer sites, contributing input references, field paths, transformations and terminal origins, followed upstream. |
| `--consumers VALUE` | Starting value or values, downstream transformations, receiving calls and zero-based formal argument positions, receiver uses and returns. |
| `--subgraph SYMBOL` | Rooted call graph with unique definition records and individual call-site edges. Include action, source, conditional status and boundary reason. Never label a call-graph edge as a value transfer. |

`--within SYMBOL` restricts a provenance or consumer search to one body. A body-local `cN` or `vN` requires `--within`. A type selector such as `EquipmentContext` matches a producer's recorded type or qualified constructor identity, not a substring of a callee or a variable name. Preserve generic and nullable type distinctions. A type may have multiple producers: return distinct, labeled starting points, never one synthetic merged value. If different declared types share the same short name, require qualification or a narrower scope. Unknown or unresolved types are not wildcards.

Resolve symbols by exact qualified name first, then an unambiguous suffix at a symbol boundary. On ambiguity return a bounded, sorted list of candidates and require the caller to narrow the query. Unknown symbol, site, value or ID is an error. A known value with no consumers is a successful empty result. Reject irrelevant flag combinations rather than silently ignoring them.

## Graph semantics

Keep the original per-body identities. `c1` and `v1` are only unique inside their qualified owner and snapshot. Store identities as structured keys, not concatenated names parsed by splitting on dots. Two calls to the same function, even on one source line, are distinct producers. Do not use physical row IDs, line numbers or type strings as producer identities.

1. Index the existing call-site `id`, `target`, `bindings`, `receiver`, `callable`, `omitted`, `result_type`, `analysis_issue`, `dispatch` and disposition metadata when present. Preserve the distinction between a formal position and a supplied argument ordinal. A null formal position stays unknown.
2. Index `flow.steps` and `flow.returns`. Each step retains its operation, ordered inputs, output type and any condition, filters, projection index or mutation call reference. Keep field paths in source order. Keep parameters, literals and unresolved expressions as distinct terminal references. Never treat omitted defaults as supplied arguments.
3. Construct one directed value relation per recorded use. Include the owning function, source identity, destination identity, use role, ordinal, formal argument position when known, path and supplied/expected types. Conditions and filters are control evidence, not ordinary value arguments. Keep alternative inputs separate. An alias of an existing value is not another invocation; `replace()` is a distinct producer.
4. Follow value relations within a body. At a call, expose its declared target and its argument bindings, and allow users to query that target's own body. Do not claim that every argument contributes to the return or that a particular caller reaches every return branch. Do not invent interprocedural provenance by matching types. Only cross body boundaries through explicit evidence; Milestone 5's body-local references alone are insufficient.
5. For call subgraphs, follow confirmed internal calls and label shared and recursive references. Preserve explicit visitor and callback candidates as conditional edges, not a guaranteed order. Unresolved candidates and alternative LSP implementations are evidence, not confirmed calls. Stop at external, excluded, missing-body and traversal-depth boundaries. Do not widen the snapshot's scope.
6. Use breadth-first traversal. Query `--depth` defaults to 1 and accepts integers 0–8 for provenance, consumers and subgraphs. Depth zero returns seeds only. One hop is one indexed relation; a field path on that relation is not another hop. Deduplicate expanded nodes by full identity, retain distinct uses and cycle edges, and do not expand a node twice. Distinguish a query depth boundary from a call truncated during analysis.

## Storage and freshness

Use a private, user-local cache outside the analyzed repository. Default to `$XDG_CACHE_HOME/typed-entrypoint-diagram/` or `~/.cache/typed-entrypoint-diagram/` when unset. Support a test-isolated override via `TYPED_ENTRYPOINT_CACHE_DIR`. Create private directories and files, avoid following caller-provided IDs as paths, parameterize SQL, and never import, execute or unpickle analyzed code. Snapshots contain source expressions and local file names; do not upload or commit them.

Use a versioned SQLite schema. Prefer a small number of tables with indexed relational keys and JSON payloads for individual records. The following are required logical records, not mandatory SQL names:

| Record | Identity and purpose |
| --- | --- |
| Snapshot | ID, schema and analyzer versions, canonical root and scope, effective settings, source fingerprint, toolchain identity, coverage and completion state. |
| Source manifest | Snapshot, relative path and content digest for every indexed source, including files with diagnostics and files without reachable bodies. |
| Root and diagnostic | Snapshot and stable ordinal, preserving original evidence. |
| Definition | Snapshot and qualified name, signature, source, expansion order, direct/conditional/boundary status and body-level metadata. |
| Call site | Snapshot, owner and local ID, source ordinal, callee, target, action, reason and per-site evidence. |
| Value and use | Snapshot, owner, kind and local identity, type, transformation or origin evidence, and ordered relations with both forward and reverse indexes. |

Index lookup by qualified symbol, producer type, call target, disposition, source identity and destination identity. A single-site query must not deserialize every site in the body. A reverse lookup must not scan every body. Preserve non-indexed Milestone 5 facts for lossless full export. Do not use a single serialized analysis blob as the query implementation. Do not duplicate the entire document in every table.

### Identity, reuse and invalidation

- Generate a stable, opaque ID from a canonical manifest of source and analysis inputs. Include resolved root and scope, language, traversal mode and limit, explicit root selection and order, LSP setting, analyzer/schema version, relevant interpreter and resolver versions/configuration, and the sorted source manifest. Exclude display budgets, page cursors, timestamps and output formatting from identity.
- Use the adapter's file-selection rules for both build and freshness checks, including package initializers, exclusions and symlink policy. Fingerprint contents, not just modification time. Detect edits, newly added files, deletions and renames, including same-size changes with restored timestamps. Include dependency/configuration inputs affecting resolution where available; document the limits of detecting changes outside the indexed scope. Do not claim freshness of arbitrary external environments.
- Reuse a matching complete snapshot before starting extraction or LSP. On source or relevant configuration change, `analyze` builds a new ID. `query` rejects a stale ID with `stale_analysis` and a concise rebuild instruction. Never mutate the meaning of a previously returned ID. Root mismatch, unsupported schema and unknown ID must be distinguishable.
- Validate the manifest before serving cached evidence. Recheck it before publishing a build assembled over changing files. If inputs changed during analysis, discard the unpublished result and return `source_changed`. Do not expose partial results. Avoid holding a database write lock during source analysis. Publish atomically, handle concurrent builds for the same identity, and roll back failed writes. Readers must see either a complete snapshot or no snapshot.
- Provide explicit local cleanup scoped to a single snapshot, `cache remove --id ID`, with the same root ownership check, including stale snapshots. Do not remove source files, other projects' data or unrelated cache directories. No automatic background cleanup is required.

## Output budgets and pagination

Defaults: `--max-bytes 16384` and `--limit 50`. Accept byte budgets from 1,024 through 65,536 and row limits from 1 through 500. Reject out-of-range values. Count the UTF-8 bytes of the complete compact JSON response, including metadata and the final newline, not an estimated token count. Enforce both limits before writing stdout. Use deterministic ordering and stable JSON serialization. Never print the raw document as a fallback.

Every paged response has `id`, `selector`, `items`, `returned`, `truncated`, `next_cursor` and `stop_reason`. Include owner and query context where applicable. `returned` equals the number of items, not the number of distinct symbols represented by the items. A page stopped by rows or bytes has `truncated: true`, a non-null `next_cursor` and `stop_reason` of `limit` or `bytes`. A completed page has `truncated: false` and null cursor and stop reason. Query depth is part of the requested slice; show any depth frontiers as boundary evidence, not endless pagination. Summary responses use `entrypoints` for the paged list instead of duplicating it in `items`.

Order roots by discovery order, calls by stored site ordinal, and graph rows by hop, qualified owner, site or step ordinal and use ordinal. Add stable tie-breakers for distinct roles or paths. `--cursor` resumes the same selector and snapshot without repeated or missing records. Bind it to the normalized filters, direction and depth. Reject malformed cursors and mismatches. A cursor is not an SQL fragment, filename or trusted serialized object. Avoid materializing an unbounded result just to slice a page.

If a record cannot fit on an otherwise empty page, return a bounded `record_too_large` error with its identity and instructions to narrow the query or use explicit full export. Do not split JSON strings, silently drop fields, produce empty pages with the same cursor, or hide the oversized record after a nonempty page. Success prints JSON only to stdout; failures return nonzero status with a compact, actionable error on stderr. Keep ordinary progress and LSP logs out of stdout and out of normal agent responses.

## Implementation boundaries

Keep CLI parsing and serialization in `scripts/trace.py` or small CLI helpers. Keep persistence, freshness, graph queries and output budgeting independent of Python AST extraction and Mermaid formatting. Suggested organization:

```text
scripts/
  storage/
    manifest.py
    schema.py
    snapshots.py
  query/
    symbols.py
    graph.py
    pagination.py
```

Expose a reader with operations for summary, roots, definition, site, direct calls, value inputs, value uses, returns, diagnostics and unresolved evidence. The reader operates on structured records, not CLI output. Both query directions must use the same indexed use records. Milestone 6 must be able to retrieve a complete body or stream a bounded subgraph in-process without parsing terminal text or invoking the CLI recursively. Keep language-specific file discovery in the adapter. Reuse existing analysis and traversal contracts; do not implement a second analyzer.

Update `SKILL.md` and `references/mermaid.md` when implementing this milestone. The agent starts with the compact summary, selects a root, retrieves the relevant function and follows individual sites or values as needed. It must not automatically exhaust cursors, dump the SQLite database, request `--full` or paste all coverage evidence into context. For subsystem requests use the stored plan for coverage accounting and retrieve only the evidence needed for each expansion. Mark Milestone 5.5 complete in `ROADMAP.md` only after verification. Leave Milestone 6 unchecked.

## Acceptance checklist

Use isolated temporary source trees and cache roots. Exercise the actual CLI across separate processes as well as the reader API. Tests must verify returned evidence and error behavior, not just file creation.

- [ ] A first analysis returns a bounded summary and durable ID. An identical second analysis reuses it without starting extraction or LSP. A new process can query it without `ty`. `--full` matches the original analysis structurally, including conditional expansions and diagnostics.
- [ ] Scope, root, mode, depth, explicit roots, LSP setting and relevant version changes cannot reuse incompatible evidence. Display settings do not change identity. Edits, same-size replacements, additions, renames and deletions invalidate old snapshots. Unrelated files outside the configured inputs do not invalidate them.
- [ ] Failed or interrupted publication leaves no queryable partial record. Concurrent builds and readers do not mix snapshots. Unknown, stale, cross-root and unsupported-version requests fail distinctly. Removing one snapshot leaves the others readable.
- [ ] Exact, suffix, ambiguous and unknown symbol lookups work. Repeated calls on one line, repeated local IDs across bodies, multiple producers of the same type, missing signatures, omitted defaults and unknown arguments remain distinguishable.
- [ ] Forward and reverse queries agree for direct use, nested fields, fan-out, fan-in, replacement, collection building, branch alternatives and return values. No type-only links or invented argument mappings appear. Zero-depth queries, cycle edges, shared helpers, conditional handlers and unavailable targets obey the boundary rules.
- [ ] Byte and row limits hold for summaries and every selector, including Unicode, escaped characters, long expressions and high fan-out. Pagination reconstructs the same ordered records as the unpaged reader. Empty results, invalid cursors, wrong-snapshot cursors, oversized records and invalid budgets have explicit outcomes.
- [ ] Verify indexed access on a scaled fixture: a single-site lookup and a reverse-use lookup read only relevant records, without parsing the full analysis. Increasing unrelated bodies does not increase default stdout beyond its budget. Report actual response sizes rather than inferred token savings.
- [ ] Smoke-test `src/core/rule_engine` if available. Compare the same snapshot's `--full` bytes, default summary bytes, `--function evaluate_alerts` bytes and one site-query byte count. Verify the `_CheckedLimitRules` split to `.function_refs` and `.check_results`, the separate `replace()` result, and the final model-results tuple. Compare coverage with `plan` under identical options. Do not pin the historical counts above.
- [ ] Run affected CLI, storage, query, analysis and planner tests, Ruff lint and formatting checks. Confirm existing `trace`, `plan`, `validate` and `render` callers remain compatible. Report the checks, remaining limitations and the measured payload sizes.

**Definition of done:** the complete analysis remains available to tools across processes, the agent can follow precise evidence in either direction within a predictable context budget, and no normal workflow requires transferring the full analysis through the model.
