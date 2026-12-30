from graph.builder import build_graph
from graph.components import components
from graph.models import CallGraph, Source
from traversal.coverage import coverage
from traversal.models import Action, Mode, TraversalRequest
from traversal.policy import classify


def _direct(graph: CallGraph, names: list[str]) -> set[str]:
    direct = set(names)
    pending = list(names)
    while pending:
        body = graph.bodies.get(pending.pop())
        if body:
            for site in body["calls"]:
                target = site["target"]
                if target and target not in direct:
                    direct.add(target)
                    pending.append(target)
    return direct


def plan(source: Source, request: TraversalRequest, roots: list[dict]) -> dict:
    names = [root["name"] for root in roots]
    graph = build_graph(source, names, request.limit)
    groups = components(graph)
    seen = set(names)
    direct = _direct(graph, names)
    limit_reason = "direct calls only" if request.mode == Mode.FUNCTION else "depth limit"
    for caller, body in graph.bodies.items():
        for site in body["calls"]:
            target = site["target"]
            cyclic = groups[caller] == groups.get(target)
            action, reason = classify(site, graph, request.mode, seen, cyclic, source)
            if action == Action.EXPAND and caller not in direct and target in direct:
                action, reason = Action.REFERENCE, "shared definition"
            if action == Action.EXPAND:
                seen.add(target)
            if action == Action.DISPATCH:
                dispatch = site["dispatch"]
                dispatch["unexpanded"] = {
                    candidate: graph.boundaries.get(candidate, limit_reason)
                    for candidate in dispatch["candidates"]
                    if candidate not in graph.bodies
                }
            site.update(action=action, reason=reason)

    return {
        "version": 1,
        "mode": request.mode,
        "depth": request.limit,
        "entrypoints": roots,
        "expansions": [name for name in graph.bodies if name in direct],
        "conditional_expansions": [name for name in graph.bodies if name not in direct],
        "boundaries": graph.boundaries,
        "coverage": coverage(graph),
        "definitions": graph.definitions,
        "bodies": graph.bodies,
    }
