from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_LABEL = 44
DEFAULT_MAX_NODES = 24


def _quote(text: str) -> str:
    return (
        text.replace('"', "#quot;")
        .replace("<", "#60;")
        .replace(">", "#62;")
        .replace("|", "/")
        .replace("\n", " ")
    )


def _truncate(text: str, limit: int = MAX_LABEL) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _source_file(source: str | None) -> str:
    if not source or source == "external":
        return "external"
    return source.rsplit(":", 1)[0]


def _short_source(source: str | None) -> str:
    if not source or source == "external":
        return "external"
    file_part, _, line = source.rpartition(":")
    if not file_part:
        return source
    return f"{Path(file_part).name}:{line}"


def _short_symbol(name: str, definition: dict[str, Any] | None) -> str:
    parts = name.split(".")
    if definition and definition.get("kind") == "method" and len(parts) >= 2:
        return f"{parts[-2]}.{parts[-1]}"
    return parts[-1]


def _boundary_cluster(site: dict[str, Any], definitions: dict[str, dict[str, Any]]) -> str:
    if group := site.get("boundary_group"):
        return str(group)
    target = site.get("target")
    if target and target in definitions:
        source = definitions[target].get("source")
        if source and source != "external":
            return _source_file(source)
        return target.partition(".")[0]
    evidence = site.get("evidence") or []
    if evidence:
        first = str(evidence[0])
        if "/" in first or first.endswith((".h", ".hpp", ".pyi", ".py", ".c")):
            return first.rsplit(":", 1)[0]
        return first.partition(".")[0]
    callee = str(site.get("callee", ""))
    if "." in callee:
        return callee.partition(".")[0]
    if "->" in callee:
        return callee.partition("->")[0]
    return str(site.get("reason") or "external")


@dataclass
class _EdgeRecord:
    caller: str
    target: str
    kind: str  # "call" | "cycle" | "dispatch"
    order: int
    count: int
    sources: list[str]
    label: str = ""


def _compute_depths_and_order(
    roots: list[str], bodies: dict[str, dict[str, Any]]
) -> tuple[dict[str, int], dict[str, int], dict[str, list[tuple[str, str, str | None]]]]:
    """Compute BFS depth, first-seen reading order, and incoming call sites per symbol."""
    depths: dict[str, int] = {}
    order: dict[str, int] = {}
    callers_of: dict[str, list[tuple[str, str, str | None]]] = defaultdict(list)
    queue: deque[str] = deque()

    def register(symbol: str, depth: int) -> None:
        if symbol not in order:
            order[symbol] = len(order)
        if symbol not in depths:
            depths[symbol] = depth
            queue.append(symbol)

    for root in roots:
        register(root, 0)

    while queue:
        caller = queue.popleft()
        level = depths[caller]
        body = bodies.get(caller)
        if not body:
            continue
        for site in body.get("calls", []):
            action = site.get("action")
            source = site.get("source", "")
            target = site.get("target")
            if target and action in {"expand", "reference", "truncated", "leaf", "boundary"}:
                callers_of[target].append((caller, source, None))
                if action != "boundary":
                    register(target, level + 1)
            if action == "dispatch":
                dispatch = site.get("dispatch") or {}
                via = site.get("callee", "dispatch")
                for candidate in dispatch.get("candidates", []):
                    callers_of[candidate].append((caller, source, via))
                    register(candidate, level + 1)

    return depths, order, callers_of


def _select_visible_symbols(
    roots: list[str],
    definitions: dict[str, dict[str, Any]],
    bodies: dict[str, dict[str, Any]],
    boundaries: dict[str, str],
    depths: dict[str, int],
    order: dict[str, int],
    callers_of: dict[str, list[tuple[str, str, str | None]]],
    *,
    max_nodes: int,
    show_all: bool,
) -> tuple[list[str], list[str]]:
    """Select which internal symbols appear as Mermaid nodes under the visual budget."""
    root_set = set(roots)
    internal_symbols = [
        name
        for name in sorted(depths, key=lambda s: (depths[s], order.get(s, 0), s))
        if name in definitions and name not in boundaries
    ]

    if show_all or len(internal_symbols) <= max_nodes:
        return internal_symbols, []

    spine_actions = {"expand", "reference", "truncated", "dispatch"}
    has_internal_calls = {
        name: any(
            site.get("action") in spine_actions
            for site in bodies.get(name, {}).get("calls", [])
        )
        for name in internal_symbols
    }
    truncated_targets = {
        site["target"]
        for body in bodies.values()
        for site in body.get("calls", [])
        if site.get("action") == "truncated" and site.get("target")
    }
    dispatch_targets = {
        candidate
        for body in bodies.values()
        for site in body.get("calls", [])
        if site.get("action") == "dispatch"
        for candidate in (site.get("dispatch") or {}).get("candidates", [])
    }

    def priority(name: str) -> tuple[int, int, int, int, int, int]:
        depth = depths[name]
        seen = order.get(name, 0)
        lines = int(definitions[name].get("lines") or 0)
        fan_in = len({caller for caller, _, _ in callers_of.get(name, ())})
        is_spine = has_internal_calls[name] or name in dispatch_targets
        is_zoom = name in truncated_targets
        if name in root_set:
            return (0, depth, 0, seen, 0, 0)
        if depth == 1 and (is_spine or is_zoom):
            return (1, depth, 0, seen, 0, 0)
        if depth == 1:
            return (2, depth, 0, seen, -lines, fan_in)
        # Depth >= 2: breadth-first by depth; within each depth keep spine/dispatch
        # before substantive leaves, and larger helpers before tiny utilities.
        sub_tier = 0 if is_spine else (1 if not is_zoom else 2)
        return (3, depth, sub_tier, -lines, fan_in, seen)

    ranked = sorted(internal_symbols, key=priority)
    selected_set = set(roots)
    for name in ranked:
        if len(selected_set) >= max_nodes:
            break
        selected_set.add(name)

    visible = [name for name in internal_symbols if name in selected_set]
    collapsed = [name for name in internal_symbols if name not in selected_set]
    return visible, collapsed


def _display_names(
    symbols: list[str], definitions: dict[str, dict[str, Any]]
) -> dict[str, str]:
    short = {name: _short_symbol(name, definitions.get(name)) for name in symbols}
    counts: dict[str, int] = defaultdict(int)
    for label in short.values():
        counts[label] += 1

    resolved = {}
    for name, label in short.items():
        if counts[label] == 1:
            resolved[name] = label
        else:
            file_stem = Path(_source_file(definitions.get(name, {}).get("source"))).stem
            candidate = (
                f"{file_stem}.{label}" if file_stem and file_stem != "external" else name
            )
            resolved[name] = candidate
    # Final fallback if even file_stem collides
    seen_counts: dict[str, int] = defaultdict(int)
    for label in resolved.values():
        seen_counts[label] += 1
    for name, label in list(resolved.items()):
        if seen_counts[label] > 1:
            resolved[name] = name
    return resolved


def render_callgraph(
    plan_result: dict[str, Any],
    *,
    max_nodes: int = DEFAULT_MAX_NODES,
    show_all: bool = False,
) -> str:
    """Deterministically render a Tier 1 call-graph map and guided reading index."""
    if max_nodes < 1:
        raise ValueError("max_nodes must be at least 1")

    entrypoints = plan_result.get("entrypoints", [])
    roots = [entry["name"] for entry in entrypoints]
    definitions = plan_result.get("definitions", {})
    bodies = plan_result.get("bodies", {})
    boundaries = plan_result.get("boundaries", {})
    conditional_set = set(plan_result.get("conditional_expansions", []))
    coverage = plan_result.get("coverage", {})
    diagnostics = plan_result.get("diagnostics", [])

    depths, order, callers_of = _compute_depths_and_order(roots, bodies)
    visible, collapsed = _select_visible_symbols(
        roots,
        definitions,
        bodies,
        boundaries,
        depths,
        order,
        callers_of,
        max_nodes=max_nodes,
        show_all=show_all,
    )
    visible_set = set(visible)
    root_set = set(roots)
    collapsed_set = set(collapsed)
    labels = _display_names(visible + collapsed, definitions)

    truncated_targets = {
        site["target"]
        for body in bodies.values()
        for site in body.get("calls", [])
        if site.get("action") == "truncated" and site.get("target")
    }

    # Collect visible edges, dispatch hubs, external boundary clusters, and unresolved sites.
    edges_by_caller: dict[str, list[_EdgeRecord]] = defaultdict(list)
    dispatch_hubs: list[tuple[str, int, str, str, list[str], dict[str, str]]] = []
    boundary_clusters: dict[str, dict[str, Any]] = {}
    boundary_edges: dict[tuple[str, str], list[str]] = defaultdict(list)
    unresolved_sites: list[dict[str, Any]] = []
    collapsed_by_caller: dict[str, list[str]] = defaultdict(list)

    for caller in visible:
        body = bodies.get(caller)
        if not body:
            continue
        seen_edge: dict[tuple[str, str], _EdgeRecord] = {}
        call_seq = 0
        for site in body.get("calls", []):
            action = site.get("action")
            source = site.get("source", "")
            callee = site.get("callee", "")
            target = site.get("target")

            if action in {"expand", "reference", "truncated", "leaf"} and target:
                if target in visible_set:
                    is_back_edge = site.get("reason") == "cycle" and depths.get(
                        target, 0
                    ) <= depths.get(caller, 0)
                    kind = "cycle" if is_back_edge else "call"
                    key = (target, "direct")
                    if key in seen_edge:
                        seen_edge[key].count += 1
                        seen_edge[key].sources.append(source)
                        if is_back_edge:
                            seen_edge[key].kind = "cycle"
                    else:
                        call_seq += 1
                        rec = _EdgeRecord(caller, target, kind, call_seq, 1, [source])
                        seen_edge[key] = rec
                        edges_by_caller[caller].append(rec)
                elif target in collapsed_set:
                    if target not in collapsed_by_caller[caller]:
                        collapsed_by_caller[caller].append(target)
                continue

            if action == "dispatch":
                dispatch = site.get("dispatch") or {}
                raw_candidates = dispatch.get("candidates", [])
                candidates = [c for c in raw_candidates if c in visible_set]
                for collapsed_cand in raw_candidates:
                    if (
                        collapsed_cand in collapsed_set
                        and collapsed_cand not in collapsed_by_caller[caller]
                    ):
                        collapsed_by_caller[caller].append(collapsed_cand)
                unexpanded = dispatch.get("unexpanded") or {}
                if not raw_candidates:
                    unresolved_sites.append(
                        {
                            "caller": caller,
                            "source": source,
                            "callee": callee,
                            "reason": f"dispatch ({dispatch.get('kind', 'dynamic')}, no candidates)",
                        }
                    )
                    continue
                call_seq += 1
                if len(candidates) == 1 and not unexpanded:
                    cand = candidates[0]
                    key = (cand, "dispatch")
                    if key in seen_edge:
                        seen_edge[key].count += 1
                        seen_edge[key].sources.append(source)
                    else:
                        rec = _EdgeRecord(
                            caller, cand, "dispatch", call_seq, 1, [source], label=callee
                        )
                        seen_edge[key] = rec
                        edges_by_caller[caller].append(rec)
                else:
                    dispatch_hubs.append(
                        (caller, call_seq, source, callee, candidates, unexpanded)
                    )
                continue

            if action == "boundary":
                cluster = _boundary_cluster(site, definitions)
                info = boundary_clusters.setdefault(
                    cluster,
                    {"callees": [], "calls": 0, "reason": site.get("reason", "boundary")},
                )
                info["calls"] += 1
                display_callee = (
                    labels[target] if target and target in labels else callee or str(target)
                )
                if display_callee not in info["callees"]:
                    info["callees"].append(display_callee)
                boundary_edges[(caller, cluster)].append(source)
                continue

            if action == "unresolved":
                unresolved_sites.append(
                    {
                        "caller": caller,
                        "source": source,
                        "callee": callee,
                        "reason": site.get("reason", "unresolved"),
                        "candidates": site.get("candidates", []),
                    }
                )

    # Cap boundary nodes in the Mermaid diagram to keep it scannable.
    max_boundaries = max(4, max_nodes // 4) if not show_all else len(boundary_clusters)
    ranked_boundaries = sorted(
        boundary_clusters.items(), key=lambda item: (-item[1]["calls"], item[0])
    )
    visible_boundaries = [name for name, _ in ranked_boundaries[:max_boundaries]]
    visible_boundary_set = set(visible_boundaries)

    # Assign stable Mermaid node IDs.
    node_ids = {name: f"n{index}" for index, name in enumerate(visible, 1)}
    boundary_ids = {name: f"b{index}" for index, name in enumerate(visible_boundaries, 1)}

    # Group visible symbols by file for Mermaid subgraphs.
    file_groups: dict[str, list[str]] = defaultdict(list)
    for name in visible:
        file_groups[_source_file(definitions.get(name, {}).get("source"))].append(name)

    def node_decl(name: str) -> str:
        nid = node_ids[name]
        display = labels[name]
        suffix = ""
        if name in truncated_targets:
            suffix = " [zoom]"
        elif collapsed_by_caller.get(name):
            suffix = f" [+{len(collapsed_by_caller[name])}]"
        text = _quote(_truncate(f"{display}(){suffix}"))
        if name in root_set:
            return f'{nid}(["{text}"]):::root'
        if name in truncated_targets:
            return f'{nid}["{text}"]:::truncated'
        return f'{nid}["{text}"]'

    mermaid_lines = ["```mermaid", "flowchart TD"]
    use_subgraphs = len(file_groups) > 1
    for group_idx, (file_path, members) in enumerate(file_groups.items(), 1):
        if use_subgraphs:
            mermaid_lines.append(f'    subgraph g{group_idx}["{_quote(file_path)}"]')
            indent = "        "
        else:
            indent = "    "
        for name in members:
            mermaid_lines.append(f"{indent}{node_decl(name)}")
        if use_subgraphs:
            mermaid_lines.append("    end")

    for cluster in visible_boundaries:
        bid = boundary_ids[cluster]
        info = boundary_clusters[cluster]
        unit = "call" if info["calls"] == 1 else "calls"
        if len(info["callees"]) == 1:
            text = _truncate(f"{info['callees'][0]}() [{Path(cluster).name}]")
        else:
            text = _truncate(f"{cluster} ({info['calls']} {unit})")
        mermaid_lines.append(f'    {bid}[["{_quote(text)}"]]:::boundary')

    # Emit edges.
    for caller in visible:
        caller_edges = edges_by_caller.get(caller, [])
        caller_hubs = [hub for hub in dispatch_hubs if hub[0] == caller]
        total_out = len(caller_edges) + len(caller_hubs)
        number_edges = caller in root_set or total_out > 1
        src = node_ids[caller]
        for rec in caller_edges:
            dst = node_ids[rec.target]
            edge_label = str(rec.order) if number_edges else ""
            tag = ""
            if rec.kind == "dispatch" and rec.label:
                tag = _truncate(rec.label, 24)
            elif rec.kind == "cycle":
                tag = "cycle"
            if tag:
                edge_label = f"{edge_label}: {tag}" if edge_label else tag
            if rec.count > 1:
                suffix = f"×{rec.count}"
                edge_label = f"{edge_label} ({suffix})" if edge_label else suffix
            arrow = "-.->" if rec.kind == "dispatch" else "-->"
            if edge_label:
                mermaid_lines.append(f'    {src} {arrow}|"{_quote(edge_label)}"| {dst}')
            else:
                mermaid_lines.append(f"    {src} {arrow} {dst}")

    caller_out_counts = {
        caller: len(edges_by_caller.get(caller, []))
        + sum(1 for hub in dispatch_hubs if hub[0] == caller)
        for caller in visible
    }
    for hub_idx, (caller, seq, _source, callee, candidates, unexpanded) in enumerate(
        dispatch_hubs, 1
    ):
        hid = f"d{hub_idx}"
        src = node_ids[caller]
        hub_text = _truncate(callee, 32)
        if unexpanded:
            hub_text = _truncate(f"{callee} (+{len(unexpanded)} unexpanded)", 38)
        mermaid_lines.append(f'    {hid}{{{{"{_quote(hub_text)}"}}}}:::dispatch')
        if caller in root_set or caller_out_counts.get(caller, 0) > 1:
            mermaid_lines.append(f'    {src} -->|"{seq}"| {hid}')
        else:
            mermaid_lines.append(f"    {src} --> {hid}")
        for cand in candidates:
            mermaid_lines.append(f"    {hid} -.-> {node_ids[cand]}")

    for (caller, cluster), sources in boundary_edges.items():
        if cluster not in visible_boundary_set:
            continue
        src = node_ids[caller]
        dst = boundary_ids[cluster]
        if len(sources) > 1:
            mermaid_lines.append(f'    {src} -.->|"×{len(sources)}"| {dst}')
        else:
            mermaid_lines.append(f"    {src} -.-> {dst}")

    mermaid_lines.extend(
        [
            "    classDef root stroke-width:3px",
            "    classDef truncated stroke-dasharray: 5 5",
            "    classDef boundary stroke-dasharray: 3 3",
            "    classDef dispatch stroke-dasharray: 4 2",
            "```",
        ]
    )

    # Assemble header + Mermaid + Guided Reading Index + Boundaries/Unresolved + Coverage.
    title = ", ".join(f"`{labels[r]}`" for r in roots) if roots else "Entrypoint Map"
    language = plan_result.get("language") or "unknown"
    mode = plan_result.get("mode", "entrypoint")
    depth_val = plan_result.get("depth")
    depth_text = "unbounded" if depth_val is None else str(depth_val)

    out = [
        f"# Entrypoint Map: {title}",
        "",
        (
            f"Language: `{language}` · Mode: `{mode}` · Depth: `{depth_text}` · "
            f"Visible nodes: `{len(visible)}/{len(visible) + len(collapsed)}`"
        ),
        "",
        *mermaid_lines,
        "",
        "## Where to Read",
        "",
        "| Order | Symbol | Definition | Called From | Role / Next Step |",
        "| --- | --- | --- | --- | --- |",
    ]

    for idx, name in enumerate(visible):
        defn = definitions.get(name, {})
        def_source = defn.get("source", "external")
        loc = f" ({defn['lines']} LOC)" if defn.get("lines") else ""
        def_cell = f"`{def_source}`{loc}"

        if name in root_set:
            reason = next(
                (ep.get("reason", "entrypoint") for ep in entrypoints if ep["name"] == name),
                "entrypoint",
            )
            called_cell = f"*{reason}*"
        else:
            raw_callers = callers_of.get(name, [])
            formatted_sites: list[str] = []
            for caller_name, call_loc, via in raw_callers[:3]:
                short_loc = _short_source(call_loc)
                entry_str = f"`{short_loc}`"
                if via:
                    entry_str += f" *(via `{via}`)*"
                elif caller_name in labels:
                    entry_str += f" (`{labels[caller_name]}`)"
                if entry_str not in formatted_sites:
                    formatted_sites.append(entry_str)
            if len(raw_callers) > 3:
                formatted_sites.append(f"+{len(raw_callers) - 3} more")
            called_cell = ", ".join(formatted_sites) or "—"

        role_cell = _describe_role(
            name,
            bodies=bodies,
            root_set=root_set,
            truncated_targets=truncated_targets,
            conditional_set=conditional_set,
            collapsed_children=collapsed_by_caller.get(name, []),
            display_name=labels[name],
        )
        out.append(f"| {idx} | `{labels[name]}()` | {def_cell} | {called_cell} | {role_cell} |")

    if boundary_clusters or collapsed:
        out.extend(["", "## Boundaries & Collapsed", ""])
        for cluster, info in ranked_boundaries:
            sample = ", ".join(f"`{c}`" for c in info["callees"][:5])
            if len(info["callees"]) > 5:
                sample += f", +{len(info['callees']) - 5} more"
            shown = "" if cluster in visible_boundary_set else " *(omitted from graph)*"
            unit = "call" if info["calls"] == 1 else "calls"
            out.append(
                f"- **Boundary `{cluster}`** ({info['calls']} {unit}, {info['reason']}): "
                f"{sample}{shown}"
            )
        if collapsed:
            items = []
            for name in collapsed[:12]:
                src = definitions.get(name, {}).get("source", "")
                loc = (
                    f" ({definitions[name]['lines']} LOC)"
                    if definitions.get(name, {}).get("lines")
                    else ""
                )
                items.append(f"`{labels[name]}()` at `{src}`{loc}")
            more = f", +{len(collapsed) - 12} more" if len(collapsed) > 12 else ""
            out.append(
                f"- **Collapsed ({len(collapsed)} lower-priority nodes; pass `--all` to show):** "
                + ", ".join(items)
                + more
            )

    if unresolved_sites or diagnostics:
        out.extend(["", "## Unresolved & Diagnostics", ""])
        grouped_unresolved: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in unresolved_sites:
            key = (item["caller"], item["callee"], item["reason"])
            bucket = grouped_unresolved.get(key)
            if bucket is None:
                grouped_unresolved[key] = {**item, "count": 1}
            else:
                bucket["count"] += 1
        grouped_list = list(grouped_unresolved.values())
        for item in grouped_list[:15]:
            cand_note = ""
            if item.get("candidates"):
                cand_list = ", ".join(f"`{c}`" for c in item["candidates"][:4])
                cand_note = f" — candidates: {cand_list}"
            count_note = f", ×{item['count']}" if item["count"] > 1 else ""
            out.append(
                f"- `{item['source']}`: `{item['callee']}` ({item['reason']}{count_note}){cand_note}"
            )
        if len(grouped_list) > 15:
            out.append(f"- *+{len(grouped_list) - 15} more distinct unresolved sites*")
        for diag in diagnostics[:10]:
            out.append(f"- Diagnostic: `{diag}`")
        if len(diagnostics) > 10:
            out.append(f"- *+{len(diagnostics) - 10} more diagnostics*")

    if coverage:
        by_action = coverage.get("by_action", {})
        parts = [f"{count} {name}" for name, count in by_action.items() if count]
        summary = ", ".join(parts) if parts else "no calls"
        extra = []
        if coverage.get("dispatch_without_candidates"):
            extra.append(
                f"{coverage['dispatch_without_candidates']} dispatch without candidates"
            )
        if coverage.get("unexpanded_dispatch_targets"):
            extra.append(
                f"{coverage['unexpanded_dispatch_targets']} unexpanded dispatch targets"
            )
        extra_str = f" · {', '.join(extra)}" if extra else ""
        out.extend(
            [
                "",
                (
                    f"Coverage: {coverage.get('call_sites', 0)} call sites across "
                    f"{coverage.get('expanded_definitions', 0)} bodies ({summary}){extra_str}."
                ),
            ]
        )

    return "\n".join(out)


def _describe_role(
    name: str,
    *,
    bodies: dict[str, dict[str, Any]],
    root_set: set[str],
    truncated_targets: set[str],
    conditional_set: set[str],
    collapsed_children: list[str],
    display_name: str,
) -> str:
    if name in truncated_targets:
        return f"truncated — zoom with `--entrypoint {display_name}`"
    body = bodies.get(name)
    if body is None:
        return "leaf (no body)"
    calls = body.get("calls", [])
    internal = sum(1 for c in calls if c.get("action") in {"expand", "reference", "truncated"})
    dispatches = sum(1 for c in calls if c.get("action") == "dispatch")
    ext = sum(1 for c in calls if c.get("action") == "boundary")

    if name in root_set:
        tag = "entrypoint"
    elif name in conditional_set:
        tag = "dispatch candidate"
    elif internal or dispatches:
        tag = "spine"
    else:
        tag = "leaf"

    details = []
    if internal:
        details.append(f"{internal} internal")
    if dispatches:
        details.append(f"{dispatches} dispatch")
    if ext:
        details.append(f"{ext} boundary")
    if collapsed_children:
        details.append(f"+{len(collapsed_children)} collapsed")
    if details:
        return f"{tag} ({', '.join(details)})"
    return tag
