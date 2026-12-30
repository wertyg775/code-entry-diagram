# Entrypoint diagrams roadmap

## Completed core & Python analysis

- [x] **Phase 1 — Trace contract and rendering.** Define the JSON Schema, validate relationships and source references, and render deterministic Mermaid data-flow graphs.
- [x] **Phase 2 — Python source extraction.** Collect signatures, call sites, constructors, return expressions, field accesses, and source locations from the AST. Follow resolvable calls from an entrypoint and mark unresolved targets.
- [x] **Phase 3 — Language-server integration.** Resolve symbols and inferred local types with `ty`, follow unique in-scope definitions, and report possible implementations separately from declared targets.
- [x] **1. Call graph.** Share a language-independent, multi-root breadth-first walk across extraction and planning.
- [x] **2. Traversal planner.** Support function, entrypoint and subsystem scopes, bounded expansion, shared references and cycles.
- [x] **3. Entrypoint discovery.** Resolve explicit symbols or infer public roots with source evidence.
- [x] **4. Coverage.** Account for each discovered call site, including excluded, unresolved, external and truncated calls.
- [x] **4.5. Resolution completeness.** Keep uncertain dispatch distinct from confirmed calls before deriving data flow.
- [x] **5. Data-flow analysis (Tier 2, Python).** Derive intraprocedural argument bindings, field paths, transformations and return provenance from source evidence.

## Two-tier language-agnostic core & deterministic `explain`

- [x] **Tier 1 language-agnostic adapter core.** Formalize `Adapter` and optional `DataFlowAdapter` protocols (`scripts/adapters/`), auto-detect languages by scope, move language-specific boundary/leaf rules out of `traversal/policy.py`, and generalize LSP position-encoding negotiation.
- [x] **6. Deterministic Tier 1 `explain` pipeline.** Render deterministic Mermaid call-graph maps directly from planned graphs (file `subgraph`s, solid/dashed dispatch hubs, clustered external boundaries, progressive node-budget leaf collapsing, `[zoom]` handles) paired with a top-down `file:line` Reading Index and coverage footer.
- [x] **Phase 4 (first non-Python adapter) — Tree-sitter C adapter.** Zero-build C extraction (`scripts/extraction/c/`) handling translation-unit `static` linkage, `.h` `static inline` definitions, `#ifdef` blocks, header declaration/macro boundaries, function-pointer callback propagation, and `struct` ops-table designated-initializer dispatch (including macro-wrapped tables such as `DEFINE_SCHED_CLASS`).

## Parked / on-demand extensions

Keep these explicitly out of the critical path until real codebase reading sessions show a concrete need:

- [ ] **Additional Tree-sitter Tier 1 adapters** (Rust, Go, TypeScript) plugging into `scripts/adapters/`.
- [ ] **Optional `--lsp` enrichment for C (`clangd`)** and other languages when build metadata (e.g. `compile_commands.json`) is present.
- [ ] **Tier 2 deterministic data-flow rendering (`explain --view dataflow`)** for Python, plus feeding `ty` inferred assignment types into `dataflow.py`.
- [ ] **5.5. Analysis storage and selective retrieval.** Local SQLite caching and paginated agent query CLI ([specification](references/milestone-5.5.md)), deferred while deterministic `explain` stays compact.
- [ ] **Separate feature: temporal sequence diagrams.** Ordered execution scenarios, state transitions, and cache invalidation timelines on explicit request.
