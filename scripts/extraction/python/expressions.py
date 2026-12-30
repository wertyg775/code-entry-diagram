import ast
from abc import ABC, abstractmethod

from analysis.provenance import Provenance, Value, common_type
from extraction.python.field_types import FieldTypes


class Expressions(Provenance, ABC):
    @abstractmethod
    def call(self, node: ast.Call) -> Value: ...
    def __init__(self, module: str, types: FieldTypes):
        super().__init__(module)
        self.types = types
        self.env: dict[str, Value] = {}

    def unknown(self, expression: str) -> Value:
        return Value(self.module, "unresolved", {"unresolved": expression})

    def project(
        self,
        value: Value,
        *,
        index: int | None = None,
        key: Value | None = None,
        iterate: bool = False,
    ) -> Value:
        module, annotation = self.types.element(
            value.module, value.type, index=index, iterate=iterate
        )
        selected = None
        if value.parts:
            if value.type.startswith("dict["):
                selected = value.parts[0 if iterate else 1]
            elif index is not None and -len(value.parts) <= index < len(value.parts):
                selected = value.parts[index]
            elif len(value.parts) == 1 and iterate:
                selected = value.parts[0]
        if selected:
            module, annotation = selected.module, selected.type
        args = [value, key] if key else [value]
        detail = {"index": index} if index is not None else {}
        return self.operation(
            "iterate" if iterate else "index",
            args,
            annotation,
            module=module,
            parts=selected.parts if selected else (),
            **detail,
        )

    def assign(self, target: ast.expr, value: Value) -> None:
        if isinstance(target, ast.Name):
            self.env[target.id] = value
        elif isinstance(target, (ast.List, ast.Tuple)):
            starred = any(isinstance(item, ast.Starred) for item in target.elts)
            for i, item in enumerate(target.elts):
                part = (
                    self.unknown(ast.unparse(item)) if starred else self.project(value, index=i)
                )
                self.assign(item.value if isinstance(item, ast.Starred) else item, part)
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            owner = self.expr(target.value)
            key = self.expr(target.slice)
            self.mutate(owner, self.operation("store", [owner, key, value], owner.type))
        elif isinstance(target, ast.Attribute):
            self.expr(target.value)
        elif isinstance(target, ast.Subscript):
            self.expr(target)

    def mutate(self, old: Value, new: Value) -> None:
        for name, value in self.env.items():
            if value is old:
                self.env[name] = new

    def comprehension(self, node) -> Value:
        outer = self.env
        self.env = outer.copy()
        filters = []
        for generator in node.generators:
            source = self.expr(generator.iter)
            self.assign(generator.target, self.project(source, iterate=True))
            filters.extend(self.expr(test).reference() for test in generator.ifs)
        if isinstance(node, ast.DictComp):
            parts = [self.expr(node.key), self.expr(node.value)]
            kind = "dict"
        else:
            parts = [self.expr(node.elt)]
            kind = {ast.ListComp: "list", ast.SetComp: "set", ast.GeneratorExp: "Iterator"}[
                type(node)
            ]
        self.env = outer
        annotation = f"{kind}[{', '.join(p.type for p in parts)}]"
        return self.operation(
            "comprehension", parts, annotation, parts=tuple(parts), filters=filters
        )

    def expr(self, node: ast.expr | None) -> Value:
        if node is None or isinstance(node, ast.Constant):
            value = node.value if node else None
            text = repr(value)
            return Value(
                self.module,
                "None" if value is None else type(value).__name__,
                {"literal": text},
            )
        if isinstance(node, ast.Name):
            return self.env.get(node.id) or self.unknown(node.id)
        if isinstance(node, ast.Attribute):
            base = self.expr(node.value)
            module, annotation = self.types.field(base.module, base.type, node.attr)
            return base.field(node.attr, module, annotation)
        if isinstance(node, ast.Call):
            return self.call(node)
        if isinstance(node, ast.NamedExpr):
            value = self.expr(node.value)
            self.assign(node.target, value)
            return value
        if isinstance(node, ast.Subscript):
            base = self.expr(node.value)
            key = self.expr(node.slice)
            if isinstance(node.slice, ast.Slice):
                return self.operation("slice", [base, key], base.type, module=base.module)
            index = None
            if isinstance(node.slice, ast.Constant) and type(node.slice.value) is int:
                index = node.slice.value
            elif (
                isinstance(node.slice, ast.UnaryOp)
                and isinstance(node.slice.op, ast.USub)
                and isinstance(node.slice.operand, ast.Constant)
                and type(node.slice.operand.value) is int
            ):
                index = -node.slice.operand.value
            return self.project(base, index=index, key=key)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return self.comprehension(node)
        if isinstance(node, ast.IfExp):
            condition = self.expr(node.test)
            arms = [self.expr(node.body), self.expr(node.orelse)]
            return self.operation(
                "conditional", arms, common_type(arms), condition=condition.reference()
            )
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            elts = [self.expr(item) for item in node.elts]
            kind = type(node).__name__.lower()
            types = ", ".join(v.type for v in elts) if kind == "tuple" else common_type(elts)
            return self.operation(kind, elts, f"{kind}[{types or '()'}]", parts=tuple(elts))
        if isinstance(node, ast.Dict):
            pairs = []
            for key, value in zip(node.keys, node.values):
                pairs.extend([self.expr(key) if key else self.unknown("**"), self.expr(value)])
            annotation = f"dict[{common_type(pairs[::2])}, {common_type(pairs[1::2])}]"
            return self.operation("dict", pairs, annotation)
        if isinstance(node, ast.Lambda):
            for default in (*node.args.defaults, *node.args.kw_defaults):
                if default:
                    self.expr(default)
            return self.unknown(ast.unparse(node))
        children = [
            self.expr(child)
            for child in ast.iter_child_nodes(node)
            if isinstance(child, ast.expr)
        ]
        kind = type(getattr(node, "op", node)).__name__
        if isinstance(node, (ast.Compare, ast.JoinedStr)):
            annotation = "bool" if isinstance(node, ast.Compare) else "str"
        else:
            annotation = "unresolved"
        return self.operation(kind, children, annotation)
