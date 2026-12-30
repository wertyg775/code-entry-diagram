from ir.validation import CallSite
from rendering.dataflow import DataFlow, View, crossing_inputs

MAX_EDGE = 24
MAX_NODE = 42


def quote(text: str) -> str:
    return text.replace('"', "#quot;").replace("<", "#60;").replace(">", "#62;")


class Diagram:
    def __init__(self, flow: DataFlow, view: View):
        self.flow = flow
        self.view = view
        self.crossings = crossing_inputs(view)
        self.visible_fields = {
            edge["from"]
            for call in view.calls
            for edge in call.get("inputs", [])
            if edge.get("path") and (edge["from"], call["id"]) not in self.crossings
        }
        self.nodes = {}
        self.edges = []
        self.details = []

    def node(self, key: str, label: str) -> None:
        if key in self.nodes:
            return
        if len(label) > MAX_NODE:
            self.details.append(f"`{key}`: `{label}`")
            label = key
        self.nodes[key] = quote(label)

    def input_source(self, key: str) -> str:
        flow = self.flow
        index = flow.ids[key]
        origin = flow.section_view[flow.calls[key].section]
        if origin != self.view.number:
            self.node(f"x{index}", f"From {origin}: {flow.call_label(key)}")
            return f"x{index}"
        return f"r{index}" if key in self.visible_fields else f"c{index}"

    def add_call(self, call: dict) -> None:
        flow = self.flow
        key = call["id"]
        index = flow.ids[key]
        label = flow.call_label(key)
        self.node(f"c{index}", label)
        args = flow.functions[call["fn"]]["args"]
        inputs = {int(edge["arg"]): edge for edge in call.get("inputs", [])}
        notes = []

        for arg, expected in enumerate(args):
            if arg not in inputs:
                notes.append(f"{arg + 1}: `{expected}`")
                continue
            edge = inputs[arg]
            value, detail = flow.argument_label(edge, expected)
            if (edge["from"], key) in self.crossings:
                producer = flow.call_label(edge["from"])
                if edge.get("path"):
                    detail = f"{flow.result(edge['from'])}{detail}"
                notes.append(f"{arg + 1} ← `{producer} → {detail or value}`")
                continue

            source = self.input_source(edge["from"])
            text = f"{arg + 1}: {value}"
            if len(text) > MAX_EDGE or "|" in value:
                detail = detail or value
                text = (
                    value if len(value) <= MAX_EDGE and "|" not in value else f"arg {arg + 1}"
                )
            self.edges.append(f'{source} -->|"{quote(text)}"| c{index}')
            if detail:
                notes.append(f"{arg + 1}: `{detail}`")

        targets = flow.destinations(key)
        terminal = key not in flow.consumed and flow.result(key) != call["fn"]
        if key in self.visible_fields or terminal or targets:
            result = flow.result(key)
            if targets:
                result += " → " + ", ".join(map(str, targets))
            self.node(f"r{index}", result)
            self.edges.append(f"c{index} --> r{index}")

        notes.extend(f"{op['op']}: {op['detail']}" for op in call.get("operations", []))
        if notes:
            self.details.append(f"`{label}` — " + " · ".join(notes))

    def markdown(self) -> list[str]:
        for call in self.view.calls:
            self.add_call(call)

        lines = ["```mermaid", "flowchart TD"]
        lines.extend(f'    {key}["{label}"]' for key, label in self.nodes.items())
        lines.extend(f"    {edge}" for edge in self.edges)
        lines.append("```")
        if self.details:
            lines.append("")
            lines.extend(f"- {detail}" for detail in self.details)
        return lines


def render(trace: dict, calls: dict[str, CallSite]) -> str:
    flow = DataFlow(trace, calls)
    entry = trace["entrypoint"]
    function = flow.functions[entry]
    lines = [f"`{entry}({', '.join(function['args'])}) -> {function['returns']}`"]

    for view in flow.views:
        names = [view.caller, *(call["fn"] for call in view.calls)]
        sources = dict.fromkeys(flow.functions[name]["source"] for name in names)
        refs = " · ".join(f"`{source}`" for source in sources if source != "external")
        lines.extend(["", f"### {view.number}. {view.title}", ""])
        if refs:
            lines.extend([refs, ""])
        lines.extend(Diagram(flow, view).markdown())

    return "\n".join(lines)
