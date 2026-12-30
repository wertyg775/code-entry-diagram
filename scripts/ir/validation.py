import json
from dataclasses import dataclass, field
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA = Path(__file__).resolve().parents[2] / "references" / "trace.schema.json"


@dataclass
class CallSite:
    section: int
    name: str
    destinations: set[int] = field(default_factory=set)


def validate_sources(functions: dict, root: Path) -> None:
    lengths = {}

    for name, function in functions.items():
        source = function["source"]
        if source == "external":
            continue

        file, line = source.rsplit(":", 1)
        path = (root / file).resolve()
        if Path(file).is_absolute() or not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"{name}: expected a source file under {root}: {file}")

        if path not in lengths:
            with path.open(encoding="utf-8") as stream:
                lengths[path] = sum(1 for _ in stream)

        if int(line) > lengths[path]:
            raise ValueError(f"{name}: source line out of range: {source}")


def validate_inputs(trace: dict, call: dict, calls: dict[str, CallSite], section: int) -> bool:
    key = call["id"]
    args = trace["functions"][call["fn"]]["args"]
    used = set()
    incoming = False

    for edge in call.get("inputs", []):
        origin, arg = edge["from"], int(edge["arg"])
        if origin not in calls:
            raise ValueError(f"{key}: expected an earlier producer, got {origin}")
        if arg >= len(args) or arg in used:
            raise ValueError(f"{key}: invalid or repeated argument index {arg}")
        used.add(arg)

        producer = calls[origin]
        value = trace["functions"][producer.name]["returns"]
        for field_name in edge.get("path", []):
            fields = trace.get("fields", {}).get(value, {})
            if field_name not in fields:
                raise ValueError(f"{key}: unknown field {value}.{field_name}")
            value = fields[field_name]

        if value != args[arg] and "via" not in edge:
            raise ValueError(f"{key}[{arg}]: explain {value} to {args[arg]} with via")

        if producer.section != section:
            producer.destinations.add(section)
            incoming = True

    return incoming


def validate(trace: dict, root: Path) -> dict[str, CallSite]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate(trace)

    functions = trace["functions"]
    entry = trace["entrypoint"]
    if entry not in functions or functions[entry]["source"] == "external":
        raise ValueError(f"{entry}: entrypoint needs a local definition")
    validate_sources(functions, root.resolve())

    calls = {}
    for number, section in enumerate(trace["sections"], 1):
        kind = section["kind"]
        if (number == 1) != (kind == "entrypoint"):
            raise ValueError("The first section must be the only entrypoint")
        if "parent" in section and section["parent"] not in calls:
            raise ValueError(f"Section {number}: expected a parent call in an earlier section")

        incoming = False
        for call in section["calls"]:
            key, name = call["id"], call["fn"]
            if key in calls:
                raise ValueError(f"{key}: duplicate call ID")
            if name not in functions:
                raise ValueError(f"{key}: unknown function {name}")

            incoming |= validate_inputs(trace, call, calls, number)
            calls[key] = CallSite(number, name)

        if kind == "handoff" and not incoming:
            raise ValueError(
                f"Section {number}: handoff needs an input from an earlier section"
            )

    return calls
