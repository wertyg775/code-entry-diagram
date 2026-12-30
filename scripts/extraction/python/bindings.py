import ast
from collections import Counter
from typing import cast

from extraction.python.index import Definition, Function, SourceIndex, dotted


def _writes(fn: Function) -> Counter[str]:
    names: Counter[str] = Counter()
    pending: list[ast.AST] = list(fn.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names[node.name] += 1
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names[node.id] += 1
        elif isinstance(node, ast.alias):
            names[node.asname or node.name.partition(".")[0]] += 1
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            names[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names[node.rest] += 1
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and (path := dotted(node))
        ):
            names[path] += 1
        pending.extend(ast.iter_child_nodes(node))
    return names


def _class_name(index: SourceIndex, module: str, expr: ast.expr | None) -> str | None:
    while isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        try:
            expr = ast.parse(expr.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(expr, ast.Subscript):
        expr = expr.value
    if not expr or not (name := dotted(expr)):
        return None
    if target := index.resolve(module, name):
        return target if target in index.fields else None
    root, _, suffix = name.partition(".")
    if alias := index.aliases.get(f"{module}.{root}"):
        return f"{alias}.{suffix}" if suffix else alias
    return None


def hierarchy(index: SourceIndex, owner: str) -> tuple[str, ...]:
    orders: dict[str, tuple[str, ...]] = {}

    def linearize(name: str) -> tuple[str, ...]:
        if name in orders:
            return orders[name]
        if name not in index.fields:
            return (name,)
        orders[name] = ()
        definition = index.definitions[name]
        bases: list[str] = []
        paths: list[list[str]] = []
        for expr in cast(ast.ClassDef, definition.node).bases:
            base = _class_name(index, definition.module, expr)
            if not base or not (order := linearize(base)):
                return ()
            bases.append(base)
            paths.append(list(order))
        paths.append(bases)
        result = [name]
        while any(paths):
            for path in paths:
                if path and not any(path[0] in other[1:] for other in paths):
                    head = path[0]
                    break
            else:
                return ()
            result.append(head)
            for path in paths:
                if path and path[0] == head:
                    path.pop(0)
        orders[name] = tuple(result)
        return orders[name]

    order = linearize(owner)
    for position, name in enumerate(order):
        if name not in index.fields:
            return order[: position + 1]
    return order or (owner,)


class Bindings:
    def __init__(self, index: SourceIndex, definition: Definition):
        self.index = index
        self.definition = definition
        self.orders: dict[str, tuple[str, ...]] = {}
        fn = cast(Function, definition.node)
        self.writes = _writes(fn)
        args = fn.args
        self.parameters = {
            arg.arg: arg.annotation
            for arg in (
                *args.posonlyargs,
                *args.args,
                *args.kwonlyargs,
                args.vararg,
                args.kwarg,
            )
            if arg
        }
        self.classmethod = any(dotted(d) == "classmethod" for d in fn.decorator_list)
        self.assignments: dict[str, ast.Assign | ast.AnnAssign] = {}
        for stmt in fn.body:
            if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                continue
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for target in targets:
                if isinstance(target, ast.Name) and self.writes[target.id] == 1 and stmt.value:
                    self.assignments[target.id] = stmt

    def _class(self, module: str, expr: ast.expr | None) -> str | None:
        name = _class_name(self.index, module, expr)
        return name if name in self.index.fields else None

    def _assignment(self, expr: ast.Name) -> ast.Assign | ast.AnnAssign | None:
        stmt = self.assignments.get(expr.id)
        if stmt and (stmt.end_lineno or stmt.lineno, stmt.end_col_offset or 0) <= (
            expr.lineno,
            expr.col_offset,
        ):
            return stmt
        return None

    def _receiver(self, expr: ast.expr) -> str | None:
        module = self.definition.module
        if isinstance(expr, ast.Name):
            if expr.id in self.writes:
                if stmt := self._assignment(expr):
                    if isinstance(stmt, ast.AnnAssign):
                        return self._class(module, stmt.annotation)
                    return self._receiver(stmt.value)
                return None
            if expr.id == self.definition.receiver:
                return self.definition.owner
            if expr.id in self.parameters:
                return self._class(module, self.parameters[expr.id])
            return self._class(module, expr)
        if isinstance(expr, ast.Call):
            target, _ = self._callable(expr.func)
            return target if target in self.index.fields else None
        if isinstance(expr, ast.Attribute):
            owner = self._member_owner(expr)
            if owner and (text := self.index.fields[owner].get(expr.attr)):
                return self._class(self.index.definitions[owner].module, ast.Constant(text))
        return None

    def _super_owner(self, call: ast.Call) -> str | None:
        owner = self.definition.owner
        receiver = self.definition.receiver
        if (
            not owner
            or not receiver
            or receiver in self.writes
            or call.keywords
            or self._shadowed("super")
        ):
            return None
        if call.args:
            if len(call.args) != 2 or dotted(call.args[1]) != receiver:
                return None
            start, _ = self._callable(call.args[0])
            if start != owner:
                return None
        return owner

    def _member_owner(self, expr: ast.Attribute) -> str | None:
        if dotted(expr) in self.writes:
            return None
        value = expr.value
        if isinstance(value, ast.Call) and dotted(value.func) == "super":
            owner = self._super_owner(value)
            if not owner:
                return None
            is_super = True
        else:
            owner = self._receiver(value)
            if not owner:
                return None
            is_super = False
        if owner not in self.orders:
            self.orders[owner] = hierarchy(self.index, owner)
        for base in self.orders[owner]:
            if is_super and base == owner:
                continue
            if base not in self.index.fields:
                break
            if (
                expr.attr in self.index.fields[base]
                or f"{base}.{expr.attr}" in self.index.definitions
            ):
                return base
            for stmt in cast(ast.ClassDef, self.index.definitions[base].node).body:
                if isinstance(stmt, ast.Assign) and any(
                    dotted(t) == expr.attr for t in stmt.targets
                ):
                    return None
        return None

    def _shadowed(self, name: str) -> bool:
        module = self.definition.module
        binding = f"{module}.{name}"
        return (
            name in self.parameters
            or name in self.writes
            or name in self.index.bindings[module]
            or binding in self.index.aliases
            or binding in self.index.definitions
        )

    def _callable(self, expr: ast.expr) -> tuple[str | None, str]:
        if isinstance(expr, ast.Name):
            if stmt := self._assignment(expr):
                target, _ = self._callable(cast(ast.expr, stmt.value))
                return target, "callable_alias"
            if (
                self.classmethod
                and expr.id == self.definition.receiver
                and expr.id not in self.writes
            ):
                return self.definition.owner, "classmethod_constructor"
        if isinstance(expr, ast.Attribute) and (owner := self._member_owner(expr)):
            if expr.attr not in self.index.fields[owner]:
                return f"{owner}.{expr.attr}", "declared_method"
            return None, ""
        if name := dotted(expr):
            root = name.partition(".")[0]
            module = self.definition.module
            if (
                root not in self.parameters
                and root not in self.writes
                and root not in self.index.bindings[module]
                and name not in self.writes
            ):
                target = self.index.resolve(module, name)
                if target:
                    owner = self.index.definitions[target].owner
                    if (
                        not owner
                        or self.index.definitions[target].node.name
                        not in self.index.fields[owner]
                    ):
                        return target, "static"
        return None, ""

    def resolve(self, node: ast.Call, site: dict) -> None:
        if site["target"] is not None:
            return
        target, resolution = self._callable(node.func)
        if target in self.index.definitions:
            site.update(target=target, resolution=resolution)
