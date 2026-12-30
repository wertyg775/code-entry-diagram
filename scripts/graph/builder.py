from collections import defaultdict, deque

from graph.models import CallGraph, Source


def build_graph(source: Source, roots: list[str], depth: int | None) -> CallGraph:
    if depth is not None and depth < 0:
        raise ValueError("depth must be nonnegative")
    graph = CallGraph(depths=dict.fromkeys(roots, 0))
    queue = deque(graph.depths)
    bindings = defaultdict(set)
    callbacks = defaultdict(list)

    def schedule(target: str, level: int) -> None:
        if target not in graph.depths:
            graph.depths[target] = level
            queue.append(target)

    while queue:
        name = queue.popleft()
        level = graph.depths[name]
        graph.definitions[name] = source.signature(name)
        if reason := source.boundary(name):
            graph.boundaries[name] = reason
            continue
        if depth is not None and level > depth:
            continue
        body = source.body(name)
        graph.bodies[name] = body
        for site in body["calls"]:
            target = site["target"]
            if target:
                schedule(target, level + 1)
                for parameter, candidate in site.get("callback_bindings", {}).items():
                    key = (target, parameter)
                    if candidate in bindings[key]:
                        continue
                    bindings[key].add(candidate)
                    for dispatch in callbacks[key]:
                        if candidate not in dispatch["candidates"]:
                            dispatch["candidates"].append(candidate)
                        schedule(candidate, level + 1)
            if dispatch := site.get("dispatch"):
                if dispatch["kind"] == "callback":
                    key = (name, dispatch.get("parameter", site["callee"]))
                    callbacks[key].append(dispatch)
                    for candidate in sorted(bindings[key]):
                        if candidate not in dispatch["candidates"]:
                            dispatch["candidates"].append(candidate)
                for candidate in dispatch["candidates"]:
                    schedule(candidate, level + 1)
    return graph
