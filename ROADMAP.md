# Typed entrypoint diagrams

- [x] **Phase 1 — Trace contract and rendering.** Define the JSON Schema, validate relationships and source references, and render deterministic Mermaid data-flow graphs.
- [x] **Phase 2 — Python source extraction.** Collect signatures, call sites, constructors, return expressions, field accesses, and source locations from the AST. Follow resolvable calls from an entrypoint and mark unresolved targets.
- [x] **Phase 3 — Language-server integration.** Resolve symbols and inferred local types with `ty`, follow unique in-scope definitions, and report possible implementations separately from declared targets.

## Traversal milestones before Phase 4

- [x] **1. Call graph.** Share a language-independent, multi-root breadth-first walk across extraction and planning.
- [x] **2. Traversal planner.** Support function, entrypoint and subsystem scopes, bounded expansion, shared references and cycles.
- [x] **3. Entrypoint discovery.** Resolve explicit symbols or infer public roots with source evidence.
- [x] **4. Coverage.** Account for each discovered call site, including excluded, unresolved, external and truncated calls.
- [x] **4.5. Resolution completeness.** Keep uncertain dispatch distinct from confirmed calls before deriving data flow.
  - [x] Classify built-in and collection methods from definition evidence, not method names.
  - [x] Preserve standard-library and third-party definitions as external boundaries.
  - [x] Follow unambiguous bound callable aliases.
  - [x] Identify classmethod construction through the declared class.
  - [x] Resolve inherited methods without guessing between possible implementations.
  - [x] Report visitor and callback dispatch separately, with conditional targets and coverage.
- [x] **5. Data-flow analysis.** Derive argument bindings, field paths, transformations and return provenance from source evidence.
  - [x] Bind supplied arguments and distinguish defaults, unpacking and unknown signatures.
  - [x] Link local producers, parameters and nested fields to their consumers.
  - [x] Track conversions, collection construction, alternative values and returns in each analyzed body.
- [ ] **5.5. Analysis storage and selective retrieval.** Persist analyses locally and query only the evidence needed within a configurable output budget. [Implementation specification](references/milestone-5.5.md)
- [ ] **6. Pipeline orchestration.** Connect planning, analysis, validation and rendering in one explain command.

## Language support

- [ ] **Phase 4 — Additional language adapters.** Feed other languages into the same trace contract, validator, and renderer.

## Separate feature: temporal sequence diagrams

- [ ] Define an execution scenario contract for ordered events, repeated calls, state transitions, callbacks, and conditional paths. Validate it independently of data dependencies and render Mermaid sequence diagrams on explicit request. Use cache hits and invalidation across timestamps as the reference scenario.
