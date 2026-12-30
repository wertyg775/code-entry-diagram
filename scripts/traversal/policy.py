from graph.models import CallGraph
from traversal.models import Action, Mode


def classify(
    site: dict, graph: CallGraph, mode: Mode, seen: set[str], cyclic: bool
) -> tuple[Action, str]:
    target = site["target"]
    if target is None:
        if dispatch := site.get("dispatch"):
            return Action.DISPATCH, dispatch["kind"]
        if site.get("candidates"):
            return Action.UNRESOLVED, "ambiguous target"
        if site["resolution"] == "external":
            return Action.BOUNDARY, "external definition" if site.get(
                "evidence"
            ) else "import outside scope"
        if site["resolution"] == "external_receiver":
            return Action.BOUNDARY, "external return type"
        if site["resolution"] == "external_factory":
            return Action.BOUNDARY, "external factory result"
        if site["resolution"] == "builtin":
            return Action.EXCLUDED, "built-in"
        return Action.UNRESOLVED, site["resolution"]
    if target in graph.boundaries:
        reason = graph.boundaries[target]
        definition = graph.definitions[target]
        if definition["kind"] == "constructor" and definition["parameters"] is None:
            return Action.LEAF, reason
        return Action.BOUNDARY, reason
    if target not in graph.bodies:
        if mode == Mode.FUNCTION:
            return Action.BOUNDARY, "direct calls only"
        return Action.TRUNCATED, "depth limit"
    if target in seen:
        return Action.REFERENCE, "cycle" if cyclic else "shared definition"
    return Action.EXPAND, "internal implementation"
