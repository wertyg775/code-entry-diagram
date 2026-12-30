from dataclasses import dataclass


@dataclass(frozen=True, slots=True, eq=False)
class Value:
    module: str
    type: str
    source: dict
    parts: tuple["Value", ...] = ()

    def reference(self) -> dict:
        return {**self.source, "type": self.type}

    def field(self, name: str, module: str, annotation: str) -> "Value":
        path = [*self.source.get("path", ()), name]
        return Value(module, annotation, {**self.source, "path": path})


def common_type(values: list[Value]) -> str:
    if not values:
        return "unresolved"
    first = values[0].type
    return first if all(v.type == first for v in values) else "unresolved"


class Provenance:
    def __init__(self, module: str):
        self.module = module
        self.steps: dict[str, dict] = {}

    def operation(
        self,
        op: str,
        inputs: list[Value],
        annotation: str = "unresolved",
        *,
        module: str | None = None,
        parts: tuple[Value, ...] = (),
        **details,
    ) -> Value:
        key = f"v{len(self.steps) + 1}"
        self.steps[key] = {
            "op": op,
            "inputs": [v.reference() for v in inputs],
            "type": annotation,
            **details,
        }
        return Value(module or self.module, annotation, {"from": key}, parts)

    def merge(self, *values: Value) -> Value:
        choices = list(dict.fromkeys(values))
        if len(choices) == 1:
            return choices[0]
        concrete = [
            v
            for v in choices
            if v.type != "list[unresolved]"
            or self.steps.get(v.source.get("from"), {}).get("inputs") != []
        ]
        if not concrete or not all(v.type.startswith("list[") for v in concrete):
            concrete = choices
        return self.operation(
            "alternative", choices, common_type(concrete), module=concrete[0].module
        )
