import ast
from functools import cached_property
from typing import cast

from extraction.python.bindings import hierarchy
from extraction.python.index import Definition, Function, SourceIndex, dotted


def callable_annotation(index: SourceIndex, module: str, node: ast.expr) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return callable_annotation(index, module, node.left) or callable_annotation(
            index, module, node.right
        )
    name = dotted(node.value if isinstance(node, ast.Subscript) else node)
    if not name:
        return False
    base, dot, rest = name.partition(".")
    if f"{module}.{base}" in index.definitions or base in index.bindings[module]:
        return False
    name = index.aliases.get(f"{module}.{base}", base) + dot + rest
    if name == "typing.Optional" and isinstance(node, ast.Subscript):
        return callable_annotation(index, module, node.slice)
    return name in {"Callable", "typing.Callable", "collections.abc.Callable"}


def hook(name: str) -> bool:
    if name == "generic_visit":
        return True
    if not name.startswith("visit_"):
        return False
    node = getattr(ast, name[6:], None)
    return isinstance(node, type) and issubclass(node, ast.AST)


class Dispatch:
    def __init__(self, index: SourceIndex, definition: Definition) -> None:
        self.index = index
        self.definition = definition
        self.receiver = definition.receiver

    @cached_property
    def parameters(self) -> set[str]:
        args = cast(Function, self.definition.node).args
        return {
            arg.arg
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)
            if arg.arg not in (self.receiver, "cls")
        }

    @cached_property
    def lineage(self) -> tuple[str, ...]:
        owner = self.definition.owner
        return hierarchy(self.index, owner) if owner else ()

    @cached_property
    def visitor(self) -> tuple[str, list[str]] | None:
        if not self.lineage or self.lineage[-1] not in {
            "ast.NodeVisitor",
            "ast.NodeTransformer",
        }:
            return None
        base = self.lineage[-1]
        if base in self.index.definitions or "visit" in self.fields:
            return None
        methods: dict[str, str] = {}
        for owner in self.lineage[:-1]:
            for item in self.index.definitions[owner].node.body:
                if isinstance(item, Function):
                    if item.name == "visit":
                        return None
                    if hook(item.name):
                        methods.setdefault(item.name, f"{owner}.{item.name}")
        return base, sorted(methods.values())

    @cached_property
    def fields(self) -> dict[str, bool]:
        fields: dict[str, bool] = {}
        for owner in self.lineage:
            definition = self.index.definitions.get(owner)
            if not definition:
                break
            module = definition.module
            for item in definition.node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    fields.setdefault(
                        item.target.id, callable_annotation(self.index, module, item.annotation)
                    )
                elif isinstance(item, ast.Assign):
                    for target in item.targets:
                        if isinstance(target, ast.Name):
                            fields.setdefault(target.id, False)
            init = self.index.definitions.get(f"{owner}.__init__")
            if not init:
                continue
            receiver = init.receiver
            args = cast(Function, init.node).args
            annotations = {
                arg.arg: arg.annotation
                for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)
            }
            for stmt in init.node.body:
                annotation: ast.expr | None
                if isinstance(stmt, ast.AnnAssign):
                    targets = [stmt.target]
                    annotation = stmt.annotation
                elif isinstance(stmt, ast.Assign):
                    targets = stmt.targets
                    annotation = (
                        annotations.get(stmt.value.id)
                        if isinstance(stmt.value, ast.Name)
                        else None
                    )
                else:
                    continue
                for target in targets:
                    if isinstance(target, ast.Attribute) and dotted(target.value) == receiver:
                        fields.setdefault(
                            target.attr,
                            annotation is not None
                            and callable_annotation(self.index, module, annotation),
                        )
        return fields

    def annotate(self, node: ast.Call, site: dict) -> None:
        callee = node.func
        kind = "callback"
        candidates: list[str] = []
        if isinstance(callee, ast.Name):
            if (
                site["target"]
                or site["resolution"] == "local"
                or callee.id not in self.parameters
            ):
                return
            evidence = f"Invocation of parameter {callee.id}"
        elif (
            isinstance(callee, ast.Attribute)
            and isinstance(callee.value, ast.Name)
            and callee.value.id == self.receiver
        ):
            if callee.attr == "visit" and self.visitor:
                kind = "visitor"
                base, candidates = self.visitor
                evidence = f"Inherited {base}.visit selects a hook by node type"
            elif not site["target"] and self.fields.get(callee.attr):
                evidence = f"{site['callee']} declared Callable"
            else:
                return
        else:
            return
        if kind == "callback":
            candidates = site.get("candidates", [])
        site.pop("candidates", None)
        site.update(
            target=None,
            resolution="dynamic",
            dispatch={"kind": kind, "candidates": candidates, "evidence": evidence},
        )
