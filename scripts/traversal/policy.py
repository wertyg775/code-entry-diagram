from graph.models import CallGraph, Source
from traversal.models import Action, Mode


def _default_unresolved(site: dict) -> tuple[Action, str]:
    resolution = site["resolution"]
    if resolution == "external":
        return Action.BOUNDARY, (
            "external definition" if site.get("evidence") else "external reference"
        )
    if resolution == "builtin":
        return Action.EXCLUDED, "built-in"
    return Action.UNRESOLVED, resolution


def classify(
    site: dict,
    graph: CallGraph,
    mode: Mode,
    seen: set[str],
    cyclic: bool,
    source: Source | None = None,
) -> tuple[Action, str]:
    target = site["target"]
    if target is None:
        if dispatch := site.get("dispatch"):
            return Action.DISPATCH, dispatch["kind"]
        if site.get("candidates"):
            return Action.UNRESOLVED, "ambiguous target"
        if source is not None and hasattr(source, "classify_unresolved"):
            kind, reason = source.classify_unresolved(site)
            return Action(kind), reason
        return _default_unresolved(site)
    if target in graph.boundaries:
        reason = graph.boundaries[target]
        definition = graph.definitions[target]
        if (
            source is not None
            and hasattr(source, "is_leaf")
            and source.is_leaf(target, definition, reason)
        ):
            return Action.LEAF, reason
        return Action.BOUNDARY, reason
    if target not in graph.bodies:
        if mode == Mode.FUNCTION:
            return Action.BOUNDARY, "direct calls only"
        return Action.TRUNCATED, "depth limit"
    if target in seen:
        return Action.REFERENCE, "cycle" if cyclic else "shared definition"
    return Action.EXPAND, "internal implementation"
