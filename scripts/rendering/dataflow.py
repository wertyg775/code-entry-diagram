from collections import Counter
from dataclasses import dataclass, field

from ir.validation import CallSite


@dataclass
class View:
    number: int
    title: str
    caller: str
    calls: list[dict] = field(default_factory=list)


def group_sections(
    trace: dict, calls: dict[str, CallSite]
) -> tuple[list[View], dict[int, int]]:
    views = []
    section_view = {}

    for section_id, section in enumerate(trace["sections"], 1):
        title = section["title"]
        if section["kind"] == "handoff":
            view = views[0]
            view.title += f" · {title}"
        else:
            caller = trace["entrypoint"]
            if "parent" in section:
                parent = calls[section["parent"]]
                caller = parent.name
                reference = f"{section_view[parent.section]}: {caller}()"
                if section["kind"] == "branch":
                    title = f"Branch from {reference} when {section['when']} — {title}"
                else:
                    title = f"Expansion of {reference} — {title}"
            view = View(len(views) + 1, title, caller)
            views.append(view)

        view.calls.extend(section["calls"])
        section_view[section_id] = view.number

    return views, section_view


def crossing_inputs(view: View) -> set[tuple[str, str]]:
    parents = {
        call["id"]: {edge["from"] for edge in call.get("inputs", [])} for call in view.calls
    }
    fan_out = Counter(source for sources in parents.values() for source in sources)
    if all(len(sources) <= 2 for sources in parents.values()) and all(
        count <= 2 for count in fan_out.values()
    ):
        return set()

    shared = {key for key in parents if fan_out[key] > 1}
    ancestors = {}
    crossings = set()
    for target, sources in parents.items():
        indirect = set()
        for source in sources:
            indirect.update(ancestors.get(source, ()))
        crossings.update((source, target) for source in sources & indirect)
        ancestors[target] = indirect | (sources & shared)
    return crossings


class DataFlow:
    def __init__(self, trace: dict, calls: dict[str, CallSite]):
        self.functions = trace["functions"]
        self.fields = trace.get("fields", {})
        self.calls = calls
        self.views, self.section_view = group_sections(trace, calls)
        self.ids = {key: index for index, key in enumerate(calls, 1)}
        self.counts = Counter(site.name for site in calls.values())
        self.consumed = {
            edge["from"]
            for view in self.views
            for call in view.calls
            for edge in call.get("inputs", [])
        }

    def call_label(self, key: str) -> str:
        name = self.calls[key].name
        return f"{name}() [{key}]" if self.counts[name] > 1 else f"{name}()"

    def result(self, key: str) -> str:
        return self.functions[self.calls[key].name]["returns"]

    def destinations(self, key: str) -> list[int]:
        site = self.calls[key]
        targets = {self.section_view[number] for number in site.destinations}
        return sorted(targets - {self.section_view[site.section]})

    def argument_label(self, edge: dict, expected: str) -> tuple[str, str]:
        supplied = self.result(edge["from"])
        path = edge.get("path", [])
        for name in path:
            supplied = self.fields[supplied][name]

        label = "." + ".".join(path) if path else supplied
        detail = f"{label}: {supplied}" if path else supplied
        if supplied != expected:
            detail += f" → {expected}"
        if "via" in edge:
            detail += f" ({edge['via']})"

        if not path and supplied == expected and "via" not in edge:
            detail = ""
        return label, detail
