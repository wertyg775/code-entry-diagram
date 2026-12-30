import ast

from analysis.provenance import Value
from extraction.python.arguments import bind_arguments, parameters_for
from extraction.python.expressions import Expressions
from extraction.python.field_types import FieldTypes
from extraction.python.index import Definition, SourceIndex, dotted


class Calls(Expressions):
    def __init__(
        self,
        index: SourceIndex,
        definition: Definition,
        signatures: dict,
        sites: dict[ast.Call, dict],
        types: FieldTypes,
    ):
        super().__init__(definition.module, types)
        self.index = index
        self.definition = definition
        self.signatures = signatures
        self.sites = sites

    def _replacement(self, node: ast.Call, args: list[Value]) -> list[dict] | None:
        if not args or not node.args:
            return None
        name = dotted(node.func)
        if not name:
            return None
        head, dot, suffix = name.partition(".")
        alias = self.index.aliases.get(f"{self.module}.{head}")
        if not alias or head in self.env or alias + dot + suffix != "dataclasses.replace":
            return None
        base = args[0]
        params = [{"name": "obj", "kind": "positional_only", "type": base.type}]
        for item in node.keywords:
            if item.arg:
                _, annotation = self.types.field(base.module, base.type, item.arg)
                params.append({"name": item.arg, "kind": "keyword_only", "type": annotation})
        return params

    def _container_method(
        self, name: str, receiver: Value, args: list[Value], result: Value
    ) -> Value:
        kind = receiver.type.partition("[")[0]
        if kind == "list" and name in {"append", "extend"} and len(args) == 1:
            item = args[0] if name == "append" else self.project(args[0], iterate=True)
            annotation = (
                receiver.type if receiver.type != "list[unresolved]" else f"list[{item.type}]"
            )
            updated = self.operation(
                name,
                [receiver, item],
                annotation,
                module=item.module,
                call=result.source["from"],
            )
            self.mutate(receiver, updated)
            return Value(self.module, "None", result.source)
        if (
            kind not in {"dict", "Mapping", "MutableMapping"}
            or args
            or name not in {"items", "keys", "values"}
        ):
            return result
        keys = self.project(receiver, iterate=True)
        values = self.project(receiver)
        if name == "items":
            element = self.operation(
                "pair",
                [keys, values],
                f"tuple[{keys.type}, {values.type}]",
                parts=(keys, values),
            )
        else:
            element = keys if name == "keys" else values
        return Value(element.module, f"Iterable[{element.type}]", result.source, (element,))

    def call(self, node: ast.Call) -> Value:
        site = self.sites[node]
        target = site["target"]
        signature = self.signatures.get(target)
        receiver = None
        if isinstance(node.func, ast.Attribute):
            receiver = self.expr(node.func.value)
            site["receiver"] = receiver.reference()
        elif not isinstance(node.func, ast.Name):
            site["callable"] = self.expr(node.func).reference()
        args = [self.expr(arg) for arg in node.args]
        args.extend(self.expr(item.value) for item in node.keywords)
        replacement = self._replacement(node, args) if not target else None
        params = replacement or parameters_for(self.index, target, signature)
        bound, omitted = bind_arguments(node, params)
        for binding, value in zip(bound, args, strict=True):
            binding["value"] = value.reference()
        site["bindings"] = bound
        site["omitted"] = omitted
        ref = {"from": site["id"]}
        if signature:
            result = Value(self.index.definitions[target].module, signature["returns"], ref)
        elif replacement:
            site["transformation"] = "dataclasses.replace"
            result = Value(args[0].module, args[0].type, ref)
        else:
            result = Value(self.module, "unresolved", ref)
            if receiver and (
                site["resolution"] == "builtin"
                or (
                    receiver.type.startswith(("list[", "dict["))
                    and self.steps.get(receiver.source.get("from"), {}).get("op")
                    in {"list", "dict", "comprehension", "append", "extend", "store"}
                )
            ):
                result = self._container_method(node.func.attr, receiver, args, result)
            elif site["resolution"] == "builtin" and site["callee"] in {
                "tuple",
                "list",
                "set",
                "frozenset",
            }:
                kind = site["callee"]
                if len(args) == 1:
                    item = self.project(args[0], iterate=True)
                    suffix = ", ..." if kind == "tuple" else ""
                    result = Value(item.module, f"{kind}[{item.type}{suffix}]", ref, (item,))
                else:
                    result = Value(self.module, f"{kind}[unresolved]", ref)
                site["transformation"] = kind
        site["result_type"] = result.type
        return result
