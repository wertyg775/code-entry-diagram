import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_LABEL_LENGTH = 52
DEFAULT_MAX_NODES = 24
MAX_BOUNDARY_SAMPLE = 5
MAX_COLLAPSED_LIST = 12
MAX_UNRESOLVED_LIST = 15
MAX_DIAGNOSTICS_LIST = 10
_LINE_DISAMBIGUATOR = re.compile(r"__L\d+$")


@dataclass(frozen=True)
class _IncomingCall:
    caller: str
    location: str
    via: str | None = None


@dataclass
class _CallEdge:
    caller: str
    target: str
    kind: str  # "call" | "cycle" | "dispatch"
    order: int
    count: int
    locations: list[str]
    label: str = ""


@dataclass
class _DispatchHub:
    caller: str
    order: int
    location: str
    callee: str
    candidates: list[str]
    unexpanded: dict[str, str]
    collapsed_count: int = 0
    count: int = 1


@dataclass
class _BoundaryCluster:
    name: str
    reason: str
    callees: list[str] = field(default_factory=list)
    call_count: int = 0


@dataclass(frozen=True)
class _UnresolvedSite:
    caller: str
    location: str
    callee: str
    reason: str
    candidates: list[str] = field(default_factory=list)


@dataclass
class _GraphView:
    edges_by_caller: dict[str, list[_CallEdge]]
    dispatch_hubs: list[_DispatchHub]
    boundary_clusters: dict[str, _BoundaryCluster]
    boundary_edges: dict[tuple[str, str], list[str]]
    unresolved_sites: list[_UnresolvedSite]
    collapsed_by_caller: dict[str, list[str]]


def _escape_mermaid_label(text: str) -> str:
    return (
        text.replace('"', "#quot;")
        .replace("<", "#60;")
        .replace(">", "#62;")
        .replace("|", "/")
        .replace("\n", " ")
    )


def _truncate_label(text: str, limit: int = MAX_LABEL_LENGTH) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _truncate_callee(callee: str, limit: int) -> str:
    """Preserve the rightmost member name when shortening chained calls like a->b->method."""
    if len(callee) <= limit:
        return callee

    for separator in ("->", "."):
        if separator in callee:
            tail = callee.rsplit(separator, 1)[-1]
            shortened = f"…{separator}{tail}"
            if len(shortened) <= limit:
                return shortened

    return _truncate_label(callee, limit)


def _format_node_location(source: str | None, *, include_file: bool) -> str:
    if not source or source == "external":
        return ""

    file_part, _, line = source.rpartition(":")
    if not line:
        return ""

    if include_file and file_part:
        return f" · {Path(file_part).name}:{line}"
    return f" :{line}"


def _format_node_label(
    *,
    display_name: str,
    source: str | None,
    include_file: bool,
    is_truncated: bool,
    collapsed_count: int,
) -> str:
    if " [" in display_name:
        base_name, raw_guard = display_name.split(" [", 1)
        guard_tag = f" [{raw_guard}"
    else:
        base_name = display_name
        guard_tag = ""

    location_tag = _format_node_location(source, include_file=include_file)

    status_tag = ""
    if is_truncated:
        status_tag = " [zoom]"
    elif collapsed_count:
        status_tag = f" [+{collapsed_count}]"

    # Keep the definition line and zoom/collapsed badge intact even when names are long.
    reserved = len(location_tag) + len(status_tag)
    name_budget = max(12, MAX_LABEL_LENGTH - reserved)
    callable_part = f"{base_name}()"

    if guard_tag:
        remaining_for_guard = name_budget - len(callable_part)
        if remaining_for_guard >= 8:
            inner_guard = guard_tag[2:-1]
            trimmed_guard = _truncate_label(inner_guard, remaining_for_guard - 3)
            guard_tag = f" [{trimmed_guard}]"
        else:
            guard_tag = ""

    if len(callable_part) + len(guard_tag) > name_budget:
        callable_part = _truncate_label(callable_part, max(8, name_budget - len(guard_tag)))

    return f"{callable_part}{location_tag}{guard_tag}{status_tag}"


def _format_callable(display_name: str) -> str:
    if " [" in display_name:
        base, qualifier = display_name.split(" [", 1)
        return f"{base}() [{qualifier}"
    return f"{display_name}()"


def _extract_source_file(source: str | None) -> str:
    if not source or source == "external":
        return "external"
    return source.rsplit(":", 1)[0]


def _format_short_location(source: str | None) -> str:
    if not source or source == "external":
        return "external"

    file_part, _, line = source.rpartition(":")
    if not file_part:
        return source
    return f"{Path(file_part).name}:{line}"


def _short_symbol_name(qualified_name: str, definition: dict[str, Any] | None) -> str:
    parts = qualified_name.split(".")
    tail = _LINE_DISAMBIGUATOR.sub("", parts[-1])
    if definition and definition.get("kind") == "method" and len(parts) >= 2:
        return f"{parts[-2]}.{tail}"
    return tail


def _resolve_boundary_cluster(
    site: dict[str, Any], definitions: dict[str, dict[str, Any]]
) -> str:
    if group := site.get("boundary_group"):
        return str(group)

    target = site.get("target")
    if target and target in definitions:
        source = definitions[target].get("source")
        if source and source != "external":
            return _extract_source_file(source)
        return target.partition(".")[0]

    evidence = site.get("evidence") or []
    if evidence:
        first_entry = str(evidence[0])
        if "/" in first_entry or first_entry.endswith((".h", ".hpp", ".pyi", ".py", ".c")):
            return first_entry.rsplit(":", 1)[0]
        return first_entry.partition(".")[0]

    callee = str(site.get("callee", ""))
    if "." in callee:
        return callee.partition(".")[0]
    if "->" in callee:
        return callee.partition("->")[0]

    return str(site.get("reason") or "external")


def _compute_traversal_metrics(
    roots: list[str], bodies: dict[str, dict[str, Any]]
) -> tuple[dict[str, int], dict[str, int], dict[str, list[_IncomingCall]]]:
    """Compute BFS depth, first-seen reading order, and incoming call sites per symbol."""
    depths: dict[str, int] = {}
    reading_order: dict[str, int] = {}
    incoming_calls: dict[str, list[_IncomingCall]] = defaultdict(list)
    queue: deque[str] = deque()

    def register(symbol: str, depth: int) -> None:
        if symbol not in reading_order:
            reading_order[symbol] = len(reading_order)
        if symbol not in depths:
            depths[symbol] = depth
            queue.append(symbol)

    for root in roots:
        register(root, 0)

    while queue:
        caller = queue.popleft()
        caller_depth = depths[caller]
        body = bodies.get(caller)
        if not body:
            continue

        for site in body.get("calls", []):
            action = site.get("action")
            location = site.get("source", "")
            target = site.get("target")

            if target and action in {"expand", "reference", "truncated", "leaf", "boundary"}:
                incoming_calls[target].append(_IncomingCall(caller, location))
                if action != "boundary":
                    register(target, caller_depth + 1)

            if action == "dispatch":
                dispatch = site.get("dispatch") or {}
                via_expression = site.get("callee", "dispatch")
                for candidate in dispatch.get("candidates", []):
                    incoming_calls[candidate].append(
                        _IncomingCall(caller, location, via=via_expression)
                    )
                    register(candidate, caller_depth + 1)

    return depths, reading_order, incoming_calls


def _select_visible_symbols(
    roots: list[str],
    definitions: dict[str, dict[str, Any]],
    bodies: dict[str, dict[str, Any]],
    boundaries: dict[str, str],
    depths: dict[str, int],
    reading_order: dict[str, int],
    incoming_calls: dict[str, list[_IncomingCall]],
    *,
    max_nodes: int,
    show_all: bool,
) -> tuple[list[str], list[str]]:
    """Select which internal symbols appear as Mermaid nodes under the visual budget."""
    root_set = set(roots)
    internal_symbols = [
        symbol
        for symbol in sorted(
            depths, key=lambda name: (depths[name], reading_order.get(name, 0), name)
        )
        if symbol in definitions and symbol not in boundaries
    ]

    if show_all or len(internal_symbols) <= max_nodes:
        return internal_symbols, []

    spine_actions = {"expand", "reference", "truncated", "dispatch"}
    has_internal_calls = {
        symbol: any(
            site.get("action") in spine_actions
            for site in bodies.get(symbol, {}).get("calls", [])
        )
        for symbol in internal_symbols
    }
    truncated_targets = _find_truncated_targets(bodies)
    dispatch_targets = {
        candidate
        for body in bodies.values()
        for site in body.get("calls", [])
        if site.get("action") == "dispatch"
        for candidate in (site.get("dispatch") or {}).get("candidates", [])
    }

    direct_depth1 = {
        symbol
        for symbol in internal_symbols
        if depths[symbol] == 1
        and any(call.via is None for call in incoming_calls.get(symbol, ()))
    }

    def selection_priority(symbol: str) -> tuple[int, int, int, int, int, int]:
        depth = depths[symbol]
        seen_index = reading_order.get(symbol, 0)
        line_count = int(definitions[symbol].get("lines") or 0)
        caller_count = len({call.caller for call in incoming_calls.get(symbol, ())})
        is_spine = has_internal_calls[symbol] or symbol in dispatch_targets
        is_zoom_target = symbol in truncated_targets

        if symbol in root_set:
            return (0, depth, 0, seen_index, 0, 0)
        if symbol in direct_depth1 and (is_spine or is_zoom_target):
            return (1, depth, 0, seen_index, 0, 0)
        if symbol in direct_depth1:
            return (2, depth, 0, seen_index, -line_count, caller_count)
        if depth == 1:
            # Depth-1 conditional/ops-table dispatch targets rank after direct callees
            # so a wide vtable fan-out does not crowd out the entrypoint's main spine.
            sub_tier = 0 if is_spine else (1 if not is_zoom_target else 2)
            return (3, depth, sub_tier, -line_count, caller_count, seen_index)

        # At depth >= 2, prioritize breadth-first spine/dispatch hubs before
        # substantive leaves, and larger helpers before tiny shared utilities.
        sub_tier = 0 if is_spine else (1 if not is_zoom_target else 2)
        return (4, depth, sub_tier, -line_count, caller_count, seen_index)

    ranked_symbols = sorted(internal_symbols, key=selection_priority)
    selected_set = set(roots)
    for symbol in ranked_symbols:
        if len(selected_set) >= max_nodes:
            break
        selected_set.add(symbol)

    visible = [symbol for symbol in internal_symbols if symbol in selected_set]
    collapsed = [symbol for symbol in internal_symbols if symbol not in selected_set]
    return visible, collapsed


def _find_truncated_targets(bodies: dict[str, dict[str, Any]]) -> set[str]:
    truncated = {
        site["target"]
        for body in bodies.values()
        for site in body.get("calls", [])
        if site.get("action") == "truncated" and site.get("target")
    }

    for body in bodies.values():
        for site in body.get("calls", []):
            if site.get("action") != "dispatch":
                continue
            unexpanded = (site.get("dispatch") or {}).get("unexpanded") or {}
            for candidate, reason in unexpanded.items():
                if reason == "depth limit":
                    truncated.add(candidate)

    return truncated


def _build_display_names(
    symbols: list[str], definitions: dict[str, dict[str, Any]]
) -> dict[str, str]:
    short_names = {
        symbol: _short_symbol_name(symbol, definitions.get(symbol)) for symbol in symbols
    }
    name_counts: dict[str, int] = defaultdict(int)
    for short_name in short_names.values():
        name_counts[short_name] += 1

    display_names: dict[str, str] = {}
    for symbol, short_name in short_names.items():
        if name_counts[short_name] == 1:
            display_names[symbol] = short_name
            continue

        definition = definitions.get(symbol, {})
        guard = definition.get("guard")
        if guard:
            display_names[symbol] = f"{short_name} [{_truncate_label(guard, 22)}]"
            continue

        file_stem = Path(_extract_source_file(definition.get("source"))).stem
        if file_stem and file_stem != "external":
            display_names[symbol] = f"{file_stem}.{short_name}"
        else:
            display_names[symbol] = symbol

    resolved_counts: dict[str, int] = defaultdict(int)
    for label in display_names.values():
        resolved_counts[label] += 1

    for symbol, label in list(display_names.items()):
        if resolved_counts[label] > 1:
            display_names[symbol] = symbol

    return display_names


def _collect_graph_view(
    visible_symbols: list[str],
    collapsed_set: set[str],
    definitions: dict[str, dict[str, Any]],
    bodies: dict[str, dict[str, Any]],
    depths: dict[str, int],
    display_names: dict[str, str],
) -> _GraphView:
    """Partition call sites of visible bodies into edges, dispatch hubs, boundaries, and gaps."""
    visible_set = set(visible_symbols)
    edges_by_caller: dict[str, list[_CallEdge]] = defaultdict(list)
    dispatch_hubs: list[_DispatchHub] = []
    boundary_clusters: dict[str, _BoundaryCluster] = {}
    boundary_edges: dict[tuple[str, str], list[str]] = defaultdict(list)
    unresolved_sites: list[_UnresolvedSite] = []
    collapsed_by_caller: dict[str, list[str]] = defaultdict(list)

    for caller in visible_symbols:
        body = bodies.get(caller)
        if not body:
            continue

        seen_edges: dict[tuple[str, str], _CallEdge] = {}
        call_sequence = 0

        for site in body.get("calls", []):
            action = site.get("action")
            location = site.get("source", "")
            callee = site.get("callee", "")
            target = site.get("target")

            if action in {"expand", "reference", "truncated", "leaf"} and target:
                call_sequence = _record_direct_call(
                    caller=caller,
                    target=target,
                    location=location,
                    reason=site.get("reason", ""),
                    visible_set=visible_set,
                    collapsed_set=collapsed_set,
                    depths=depths,
                    seen_edges=seen_edges,
                    edges_by_caller=edges_by_caller,
                    collapsed_by_caller=collapsed_by_caller,
                    call_sequence=call_sequence,
                )
            elif action == "dispatch":
                call_sequence = _record_dispatch_site(
                    caller=caller,
                    site=site,
                    visible_set=visible_set,
                    collapsed_set=collapsed_set,
                    seen_edges=seen_edges,
                    edges_by_caller=edges_by_caller,
                    dispatch_hubs=dispatch_hubs,
                    unresolved_sites=unresolved_sites,
                    collapsed_by_caller=collapsed_by_caller,
                    call_sequence=call_sequence,
                )
            elif action == "boundary":
                _record_boundary_site(
                    caller=caller,
                    site=site,
                    definitions=definitions,
                    display_names=display_names,
                    boundary_clusters=boundary_clusters,
                    boundary_edges=boundary_edges,
                )
            elif action == "unresolved":
                unresolved_sites.append(
                    _UnresolvedSite(
                        caller=caller,
                        location=location,
                        callee=callee,
                        reason=site.get("reason", "unresolved"),
                        candidates=list(site.get("candidates", [])),
                    )
                )

    return _GraphView(
        edges_by_caller=edges_by_caller,
        dispatch_hubs=dispatch_hubs,
        boundary_clusters=boundary_clusters,
        boundary_edges=boundary_edges,
        unresolved_sites=unresolved_sites,
        collapsed_by_caller=collapsed_by_caller,
    )


def _record_direct_call(
    *,
    caller: str,
    target: str,
    location: str,
    reason: str,
    visible_set: set[str],
    collapsed_set: set[str],
    depths: dict[str, int],
    seen_edges: dict[tuple[str, str], _CallEdge],
    edges_by_caller: dict[str, list[_CallEdge]],
    collapsed_by_caller: dict[str, list[str]],
    call_sequence: int,
) -> int:
    if target not in visible_set:
        if target in collapsed_set and target not in collapsed_by_caller[caller]:
            collapsed_by_caller[caller].append(target)
        return call_sequence

    is_back_edge = reason == "cycle" and depths.get(target, 0) <= depths.get(caller, 0)
    edge_kind = "cycle" if is_back_edge else "call"
    edge_key = (target, "direct")

    if edge_key in seen_edges:
        existing = seen_edges[edge_key]
        existing.count += 1
        existing.locations.append(location)
        if is_back_edge:
            existing.kind = "cycle"
        return call_sequence

    next_sequence = call_sequence + 1
    edge = _CallEdge(caller, target, edge_kind, next_sequence, 1, [location])
    seen_edges[edge_key] = edge
    edges_by_caller[caller].append(edge)
    return next_sequence


def _record_dispatch_site(
    *,
    caller: str,
    site: dict[str, Any],
    visible_set: set[str],
    collapsed_set: set[str],
    seen_edges: dict[tuple[str, str], _CallEdge],
    edges_by_caller: dict[str, list[_CallEdge]],
    dispatch_hubs: list[_DispatchHub],
    unresolved_sites: list[_UnresolvedSite],
    collapsed_by_caller: dict[str, list[str]],
    call_sequence: int,
) -> int:
    location = site.get("source", "")
    callee = site.get("callee", "")
    dispatch = site.get("dispatch") or {}
    all_candidates = dispatch.get("candidates", [])
    unexpanded = dispatch.get("unexpanded") or {}

    for candidate in all_candidates:
        if candidate in collapsed_set and candidate not in collapsed_by_caller[caller]:
            collapsed_by_caller[caller].append(candidate)

    if not all_candidates:
        dispatch_kind = dispatch.get("kind", "dynamic")
        unresolved_sites.append(
            _UnresolvedSite(
                caller=caller,
                location=location,
                callee=callee,
                reason=f"dispatch ({dispatch_kind}, no candidates)",
            )
        )
        return call_sequence

    visible_candidates = [symbol for symbol in all_candidates if symbol in visible_set]
    collapsed_candidates = [symbol for symbol in all_candidates if symbol in collapsed_set]
    has_zoomable_unexpanded = any(reason == "depth limit" for reason in unexpanded.values())

    # Skip dangling dispatch hexagons with no visible targets unless they represent
    # a depth-limited zoom point (collapsed/macro-only hubs are already accounted for).
    if not visible_candidates and not has_zoomable_unexpanded:
        return call_sequence

    if len(visible_candidates) == 1 and not unexpanded and not collapsed_candidates:
        only_candidate = visible_candidates[0]
        edge_key = (only_candidate, "dispatch")
        if edge_key in seen_edges:
            seen_edges[edge_key].count += 1
            seen_edges[edge_key].locations.append(location)
            return call_sequence

        next_sequence = call_sequence + 1
        edge = _CallEdge(
            caller,
            only_candidate,
            "dispatch",
            next_sequence,
            1,
            [location],
            label=callee,
        )
        seen_edges[edge_key] = edge
        edges_by_caller[caller].append(edge)
        return next_sequence

    # Deduplicate repeated identical dispatch hubs inside the same caller.
    for existing_hub in dispatch_hubs:
        if (
            existing_hub.caller == caller
            and existing_hub.callee == callee
            and existing_hub.candidates == visible_candidates
        ):
            existing_hub.count += 1
            return call_sequence

    next_sequence = call_sequence + 1
    dispatch_hubs.append(
        _DispatchHub(
            caller=caller,
            order=next_sequence,
            location=location,
            callee=callee,
            candidates=visible_candidates,
            unexpanded=unexpanded,
            collapsed_count=len(collapsed_candidates),
        )
    )
    return next_sequence


def _record_boundary_site(
    *,
    caller: str,
    site: dict[str, Any],
    definitions: dict[str, dict[str, Any]],
    display_names: dict[str, str],
    boundary_clusters: dict[str, _BoundaryCluster],
    boundary_edges: dict[tuple[str, str], list[str]],
) -> None:
    cluster_name = _resolve_boundary_cluster(site, definitions)
    cluster = boundary_clusters.get(cluster_name)
    if cluster is None:
        cluster = _BoundaryCluster(
            name=cluster_name,
            reason=site.get("reason", "boundary"),
        )
        boundary_clusters[cluster_name] = cluster

    cluster.call_count += 1
    target = site.get("target")
    callee = site.get("callee", "")
    callee_label = (
        display_names[target] if target and target in display_names else callee or str(target)
    )
    if callee_label not in cluster.callees:
        cluster.callees.append(callee_label)

    boundary_edges[(caller, cluster_name)].append(site.get("source", ""))


def _format_edge_label(edge: _CallEdge, *, include_order: bool) -> str:
    label = str(edge.order) if include_order else ""

    tag = ""
    if edge.kind == "dispatch" and edge.label:
        tag = _truncate_label(edge.label, 24)
    elif edge.kind == "cycle":
        tag = "cycle"

    if tag:
        label = f"{label}: {tag}" if label else tag

    if edge.count > 1:
        count_suffix = f"×{edge.count}"
        label = f"{label} ({count_suffix})" if label else count_suffix

    return label


def _render_mermaid_diagram(
    *,
    visible_symbols: list[str],
    visible_boundaries: list[str],
    root_set: set[str],
    truncated_targets: set[str],
    definitions: dict[str, dict[str, Any]],
    display_names: dict[str, str],
    graph_view: _GraphView,
) -> list[str]:
    node_ids = {symbol: f"n{index}" for index, symbol in enumerate(visible_symbols, 1)}
    boundary_ids = {name: f"b{index}" for index, name in enumerate(visible_boundaries, 1)}
    visible_boundary_set = set(visible_boundaries)

    file_groups: dict[str, list[str]] = defaultdict(list)
    for symbol in visible_symbols:
        source_file = _extract_source_file(definitions.get(symbol, {}).get("source"))
        file_groups[source_file].append(symbol)

    lines = ["```mermaid", "flowchart TD"]

    use_subgraphs = len(file_groups) > 1
    for group_index, (file_path, members) in enumerate(file_groups.items(), 1):
        if use_subgraphs:
            lines.append(f'    subgraph g{group_index}["{_escape_mermaid_label(file_path)}"]')
            indent = "        "
        else:
            indent = "    "

        for symbol in members:
            declaration = _format_node_declaration(
                node_id=node_ids[symbol],
                display_name=display_names[symbol],
                source=definitions.get(symbol, {}).get("source"),
                include_file=(not use_subgraphs),
                is_root=(symbol in root_set),
                is_truncated=(symbol in truncated_targets),
                collapsed_count=len(graph_view.collapsed_by_caller.get(symbol, [])),
            )
            lines.append(f"{indent}{declaration}")

        if use_subgraphs:
            lines.append("    end")

    for cluster_name in visible_boundaries:
        boundary_id = boundary_ids[cluster_name]
        cluster = graph_view.boundary_clusters[cluster_name]
        unit = "call" if cluster.call_count == 1 else "calls"
        if len(cluster.callees) == 1:
            label = _truncate_label(f"{cluster.callees[0]}() [{Path(cluster_name).name}]")
        else:
            label = _truncate_label(f"{cluster_name} ({cluster.call_count} {unit})")
        lines.append(f'    {boundary_id}[["{_escape_mermaid_label(label)}"]]:::boundary')

    outgoing_counts = {
        caller: len(graph_view.edges_by_caller.get(caller, []))
        + sum(1 for hub in graph_view.dispatch_hubs if hub.caller == caller)
        for caller in visible_symbols
    }

    for caller in visible_symbols:
        include_order = caller in root_set or outgoing_counts[caller] > 1
        source_node = node_ids[caller]

        for edge in graph_view.edges_by_caller.get(caller, []):
            target_node = node_ids[edge.target]
            edge_label = _format_edge_label(edge, include_order=include_order)
            arrow = "-.->" if edge.kind == "dispatch" else "-->"
            if edge_label:
                escaped = _escape_mermaid_label(edge_label)
                lines.append(f'    {source_node} {arrow}|"{escaped}"| {target_node}')
            else:
                lines.append(f"    {source_node} {arrow} {target_node}")

    for hub_index, hub in enumerate(graph_view.dispatch_hubs, 1):
        hub_id = f"d{hub_index}"
        source_node = node_ids[hub.caller]
        hidden_count = len(hub.unexpanded) + hub.collapsed_count
        short_callee = _truncate_callee(hub.callee, 30)
        if hidden_count:
            hub_label = _truncate_label(f"{short_callee} (+{hidden_count} more)", 40)
        else:
            hub_label = short_callee

        lines.append(f'    {hub_id}{{{{"{_escape_mermaid_label(hub_label)}"}}}}:::dispatch')

        include_order = hub.caller in root_set or outgoing_counts.get(hub.caller, 0) > 1
        hub_edge_label = str(hub.order) if include_order else ""
        if hub.count > 1:
            suffix = f"×{hub.count}"
            hub_edge_label = f"{hub_edge_label} ({suffix})" if hub_edge_label else suffix

        if hub_edge_label:
            lines.append(
                f'    {source_node} -->|"{_escape_mermaid_label(hub_edge_label)}"| {hub_id}'
            )
        else:
            lines.append(f"    {source_node} --> {hub_id}")

        for candidate in hub.candidates:
            lines.append(f"    {hub_id} -.-> {node_ids[candidate]}")

    for (caller, cluster_name), locations in graph_view.boundary_edges.items():
        if cluster_name not in visible_boundary_set:
            continue
        source_node = node_ids[caller]
        target_node = boundary_ids[cluster_name]
        if len(locations) > 1:
            lines.append(f'    {source_node} -.->|"×{len(locations)}"| {target_node}')
        else:
            lines.append(f"    {source_node} -.-> {target_node}")

    lines.extend(
        [
            "    classDef root stroke-width:3px",
            "    classDef truncated stroke-dasharray: 5 5",
            "    classDef boundary stroke-dasharray: 3 3",
            "    classDef dispatch stroke-dasharray: 4 2",
            "```",
        ]
    )
    return lines


def _format_node_declaration(
    *,
    node_id: str,
    display_name: str,
    source: str | None,
    include_file: bool,
    is_root: bool,
    is_truncated: bool,
    collapsed_count: int,
) -> str:
    raw_label = _format_node_label(
        display_name=display_name,
        source=source,
        include_file=include_file,
        is_truncated=is_truncated,
        collapsed_count=collapsed_count,
    )
    escaped_label = _escape_mermaid_label(raw_label)

    if is_root:
        return f'{node_id}(["{escaped_label}"]):::root'
    if is_truncated:
        return f'{node_id}["{escaped_label}"]:::truncated'
    return f'{node_id}["{escaped_label}"]'


def _render_reading_table(
    *,
    visible_symbols: list[str],
    entrypoints: list[dict[str, Any]],
    root_set: set[str],
    definitions: dict[str, dict[str, Any]],
    bodies: dict[str, dict[str, Any]],
    truncated_targets: set[str],
    conditional_set: set[str],
    incoming_calls: dict[str, list[_IncomingCall]],
    collapsed_by_caller: dict[str, list[str]],
    display_names: dict[str, str],
) -> list[str]:
    root_reasons = {entry["name"]: entry.get("reason", "entrypoint") for entry in entrypoints}

    lines = [
        "## Where to Read",
        "",
        "| Order | Symbol | Definition | Called From | Role / Next Step |",
        "| --- | --- | --- | --- | --- |",
    ]

    for index, symbol in enumerate(visible_symbols):
        definition = definitions.get(symbol, {})
        source = definition.get("source", "external")
        loc_suffix = f" ({definition['lines']} LOC)" if definition.get("lines") else ""
        definition_cell = f"`{source}`{loc_suffix}"

        if symbol in root_set:
            called_from_cell = f"*{root_reasons.get(symbol, 'entrypoint')}*"
        else:
            called_from_cell = _format_incoming_call_cell(
                incoming_calls.get(symbol, []), display_names
            )

        role_cell = _describe_symbol_role(
            symbol,
            definition=definition,
            bodies=bodies,
            root_set=root_set,
            truncated_targets=truncated_targets,
            conditional_set=conditional_set,
            collapsed_children=collapsed_by_caller.get(symbol, []),
            display_name=display_names[symbol],
        )
        lines.append(
            f"| {index} | `{_format_callable(display_names[symbol])}` | {definition_cell} "
            f"| {called_from_cell} | {role_cell} |"
        )

    return lines


def _format_incoming_call_cell(
    calls: list[_IncomingCall], display_names: dict[str, str]
) -> str:
    formatted: list[str] = []
    for call in calls[:3]:
        short_location = _format_short_location(call.location)
        entry = f"`{short_location}`"
        if call.via:
            entry += f" *(via `{call.via}`)*"
        elif call.caller in display_names:
            entry += f" (`{display_names[call.caller]}`)"
        if entry not in formatted:
            formatted.append(entry)

    if len(calls) > 3:
        formatted.append(f"+{len(calls) - 3} more")

    return ", ".join(formatted) or "—"


def _describe_symbol_role(
    symbol: str,
    *,
    definition: dict[str, Any],
    bodies: dict[str, dict[str, Any]],
    root_set: set[str],
    truncated_targets: set[str],
    conditional_set: set[str],
    collapsed_children: list[str],
    display_name: str,
) -> str:
    guard = definition.get("guard")
    guard_note = f"#ifdef {guard}" if guard else ""

    if symbol in truncated_targets:
        zoom_target = symbol if " [" in display_name else display_name
        suffix = f" ({guard_note})" if guard_note else ""
        return f"truncated{suffix} — zoom with `--entrypoint {zoom_target}`"

    body = bodies.get(symbol)
    if body is None:
        return f"leaf ({guard_note})" if guard_note else "leaf (no body)"

    calls = body.get("calls", [])
    internal_count = sum(
        1 for site in calls if site.get("action") in {"expand", "reference", "truncated"}
    )
    dispatch_count = sum(1 for site in calls if site.get("action") == "dispatch")
    boundary_count = sum(1 for site in calls if site.get("action") == "boundary")

    if symbol in root_set:
        role = "entrypoint"
    elif symbol in conditional_set:
        role = "dispatch candidate"
    elif internal_count or dispatch_count:
        role = "spine"
    else:
        role = "leaf"

    details: list[str] = []
    if guard_note:
        details.append(guard_note)
    if internal_count:
        details.append(f"{internal_count} internal")
    if dispatch_count:
        details.append(f"{dispatch_count} dispatch")
    if boundary_count:
        details.append(f"{boundary_count} boundary")
    if collapsed_children:
        details.append(f"+{len(collapsed_children)} collapsed")

    return f"{role} ({', '.join(details)})" if details else role


def _render_boundaries_and_collapsed(
    *,
    ranked_boundaries: list[tuple[str, _BoundaryCluster]],
    visible_boundary_set: set[str],
    collapsed_symbols: list[str],
    definitions: dict[str, dict[str, Any]],
    display_names: dict[str, str],
) -> list[str]:
    if not ranked_boundaries and not collapsed_symbols:
        return []

    lines = ["", "## Boundaries & Collapsed", ""]

    for cluster_name, cluster in ranked_boundaries:
        sample = ", ".join(f"`{callee}`" for callee in cluster.callees[:MAX_BOUNDARY_SAMPLE])
        if len(cluster.callees) > MAX_BOUNDARY_SAMPLE:
            sample += f", +{len(cluster.callees) - MAX_BOUNDARY_SAMPLE} more"

        visibility_note = (
            "" if cluster_name in visible_boundary_set else " *(omitted from graph)*"
        )
        unit = "call" if cluster.call_count == 1 else "calls"
        lines.append(
            f"- **Boundary `{cluster_name}`** ({cluster.call_count} {unit}, {cluster.reason}): "
            f"{sample}{visibility_note}"
        )

    if collapsed_symbols:
        formatted_items: list[str] = []
        for symbol in collapsed_symbols[:MAX_COLLAPSED_LIST]:
            definition = definitions.get(symbol, {})
            source = definition.get("source", "")
            loc_suffix = f" ({definition['lines']} LOC)" if definition.get("lines") else ""
            formatted_items.append(
                f"`{_format_callable(display_names[symbol])}` at `{source}`{loc_suffix}"
            )

        overflow = (
            f", +{len(collapsed_symbols) - MAX_COLLAPSED_LIST} more"
            if len(collapsed_symbols) > MAX_COLLAPSED_LIST
            else ""
        )
        lines.append(
            f"- **Collapsed ({len(collapsed_symbols)} lower-priority nodes; "
            f"pass `--all` to show):** " + ", ".join(formatted_items) + overflow
        )

    return lines


def _render_unresolved_and_diagnostics(
    unresolved_sites: list[_UnresolvedSite], diagnostics: list[str]
) -> list[str]:
    if not unresolved_sites and not diagnostics:
        return []

    grouped: dict[tuple[str, str, str], tuple[_UnresolvedSite, int]] = {}
    for site in unresolved_sites:
        key = (site.caller, site.callee, site.reason)
        if key in grouped:
            first_site, count = grouped[key]
            grouped[key] = (first_site, count + 1)
        else:
            grouped[key] = (site, 1)

    grouped_entries = list(grouped.values())
    lines = ["", "## Unresolved & Diagnostics", ""]

    for site, count in grouped_entries[:MAX_UNRESOLVED_LIST]:
        candidate_note = ""
        if site.candidates:
            preview = ", ".join(f"`{candidate}`" for candidate in site.candidates[:4])
            candidate_note = f" — candidates: {preview}"

        count_note = f", ×{count}" if count > 1 else ""
        lines.append(
            f"- `{site.location}`: `{site.callee}` ({site.reason}{count_note}){candidate_note}"
        )

    if len(grouped_entries) > MAX_UNRESOLVED_LIST:
        remaining = len(grouped_entries) - MAX_UNRESOLVED_LIST
        lines.append(f"- *+{remaining} more distinct unresolved sites*")

    for diagnostic in diagnostics[:MAX_DIAGNOSTICS_LIST]:
        lines.append(f"- Diagnostic: `{diagnostic}`")

    if len(diagnostics) > MAX_DIAGNOSTICS_LIST:
        lines.append(f"- *+{len(diagnostics) - MAX_DIAGNOSTICS_LIST} more diagnostics*")

    return lines


def _render_coverage_footer(coverage: dict[str, Any]) -> list[str]:
    if not coverage:
        return []

    by_action = coverage.get("by_action", {})
    action_parts = [f"{count} {action}" for action, count in by_action.items() if count]
    summary = ", ".join(action_parts) if action_parts else "no calls"

    extra_notes: list[str] = []
    if coverage.get("dispatch_without_candidates"):
        extra_notes.append(
            f"{coverage['dispatch_without_candidates']} dispatch without candidates"
        )
    if coverage.get("unexpanded_dispatch_targets"):
        extra_notes.append(
            f"{coverage['unexpanded_dispatch_targets']} unexpanded dispatch targets"
        )
    extra_suffix = f" · {', '.join(extra_notes)}" if extra_notes else ""

    return [
        "",
        (
            f"Coverage: {coverage.get('call_sites', 0)} call sites across "
            f"{coverage.get('expanded_definitions', 0)} bodies ({summary}){extra_suffix}."
        ),
    ]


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

    depths, reading_order, incoming_calls = _compute_traversal_metrics(roots, bodies)
    visible_symbols, collapsed_symbols = _select_visible_symbols(
        roots,
        definitions,
        bodies,
        boundaries,
        depths,
        reading_order,
        incoming_calls,
        max_nodes=max_nodes,
        show_all=show_all,
    )

    root_set = set(roots)
    display_names = _build_display_names(visible_symbols + collapsed_symbols, definitions)
    truncated_targets = _find_truncated_targets(bodies)
    graph_view = _collect_graph_view(
        visible_symbols=visible_symbols,
        collapsed_set=set(collapsed_symbols),
        definitions=definitions,
        bodies=bodies,
        depths=depths,
        display_names=display_names,
    )

    ranked_boundaries = sorted(
        graph_view.boundary_clusters.items(),
        key=lambda pair: (-pair[1].call_count, pair[0]),
    )
    max_boundaries = max(4, max_nodes // 4) if not show_all else len(ranked_boundaries)
    visible_boundaries = [name for name, _ in ranked_boundaries[:max_boundaries]]

    title = (
        ", ".join(f"`{display_names[root]}`" for root in roots) if roots else "Entrypoint Map"
    )
    language = plan_result.get("language") or "unknown"
    mode = plan_result.get("mode", "entrypoint")
    depth_value = plan_result.get("depth")
    depth_text = "unbounded" if depth_value is None else str(depth_value)

    sections = [
        f"# Entrypoint Map: {title}",
        "",
        (
            f"Language: `{language}` · Mode: `{mode}` · Depth: `{depth_text}` · "
            f"Visible nodes: `{len(visible_symbols)}/{len(visible_symbols) + len(collapsed_symbols)}`"
        ),
        "",
        *_render_mermaid_diagram(
            visible_symbols=visible_symbols,
            visible_boundaries=visible_boundaries,
            root_set=root_set,
            truncated_targets=truncated_targets,
            definitions=definitions,
            display_names=display_names,
            graph_view=graph_view,
        ),
        "",
        *_render_reading_table(
            visible_symbols=visible_symbols,
            entrypoints=entrypoints,
            root_set=root_set,
            definitions=definitions,
            bodies=bodies,
            truncated_targets=truncated_targets,
            conditional_set=conditional_set,
            incoming_calls=incoming_calls,
            collapsed_by_caller=graph_view.collapsed_by_caller,
            display_names=display_names,
        ),
        *_render_boundaries_and_collapsed(
            ranked_boundaries=ranked_boundaries,
            visible_boundary_set=set(visible_boundaries),
            collapsed_symbols=collapsed_symbols,
            definitions=definitions,
            display_names=display_names,
        ),
        *_render_unresolved_and_diagnostics(
            graph_view.unresolved_sites, plan_result.get("diagnostics", [])
        ),
        *_render_coverage_footer(plan_result.get("coverage", {})),
    ]

    return "\n".join(sections)
