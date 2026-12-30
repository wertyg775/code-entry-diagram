from collections import Counter

from graph.models import CallGraph
from traversal.models import Action


def coverage(graph: CallGraph) -> dict:
    counts = Counter(site["action"] for body in graph.bodies.values() for site in body["calls"])
    dispatches = [
        site["dispatch"]
        for body in graph.bodies.values()
        for site in body["calls"]
        if site["action"] == Action.DISPATCH
    ]
    return {
        "call_sites": counts.total(),
        "dispatch_without_candidates": sum(not d["candidates"] for d in dispatches),
        "unexpanded_dispatch_targets": sum(len(d["unexpanded"]) for d in dispatches),
        "by_action": {action: counts[action] for action in Action},
        "expanded_definitions": len(graph.bodies),
    }
