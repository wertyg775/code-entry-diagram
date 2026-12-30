import ast
from typing import cast

from analysis.provenance import Value
from extraction.python.call_flow import Calls
from extraction.python.field_types import FieldTypes
from extraction.python.index import Function, SourceIndex, annotation


class BodyAnalysis(Calls):
    def analyze(self, signature: dict) -> dict:
        fn = cast(Function, self.definition.node)
        self.returns = []
        self.exits = []
        args = fn.args
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if not arg:
                continue
            declared = annotation(arg.annotation)
            if arg.arg == self.definition.receiver:
                declared = self.definition.owner.rsplit(".", 1)[-1]
            elif arg is args.vararg:
                declared = f"tuple[{declared}, ...]"
            elif arg is args.kwarg:
                declared = f"dict[str, {declared}]"
            self.env[arg.arg] = Value(self.module, declared, {"parameter": arg.arg})
        falls_through = self.block(fn.body)
        if falls_through and signature["kind"] != "constructor":
            self.returns.append({"implicit": True, "value": self.expr(None).reference()})
        return {
            "declared_return": signature["returns"],
            "steps": self.steps,
            "returns": self.returns,
        }

    def join(self, branches: list[dict]) -> None:
        self.env = {}
        for name in dict.fromkeys(key for branch in branches for key in branch):
            values = [
                branch[name] if name in branch else self.unknown(name) for branch in branches
            ]
            self.env[name] = self.merge(*values)

    def branch(self, body: list[ast.stmt]) -> dict | None:
        outer = self.env
        self.env = outer.copy()
        falls_through = self.block(body)
        result = self.env if falls_through else None
        self.env = outer
        return result

    def block(self, statements: list[ast.stmt]) -> bool:
        for statement in statements:
            if not self.statement(statement):
                return False
        return True

    def statement(self, node: ast.stmt) -> bool:
        if isinstance(node, ast.Return):
            value = self.expr(node.value)
            self.returns.append(
                {"source": f"{self.definition.file}:{node.lineno}", "value": value.reference()}
            )
            return False
        if isinstance(node, ast.Assign):
            value = self.expr(node.value)
            for target in node.targets:
                self.assign(target, value)
        elif isinstance(node, ast.AnnAssign):
            self.expr(node.annotation)
            if node.value:
                value = self.expr(node.value)
                if "unresolved" in value.type:
                    value = Value(
                        self.module, annotation(node.annotation), value.source, value.parts
                    )
                self.assign(node.target, value)
        elif isinstance(node, ast.AugAssign):
            self.assign(
                node.target,
                self.operation(
                    type(node.op).__name__, [self.expr(node.target), self.expr(node.value)]
                ),
            )
        elif isinstance(node, ast.If):
            self.expr(node.test)
            arms = [
                branch
                for branch in (self.branch(node.body), self.branch(node.orelse))
                if branch is not None
            ]
            if not arms:
                return False
            self.join(arms)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            before = self.env.copy()
            exits = self.exits
            self.exits = []
            if isinstance(node, ast.While):
                self.expr(node.test)
            else:
                self.assign(node.target, self.project(self.expr(node.iter), iterate=True))
            if self.block(node.body):
                self.exits.append(self.env)
            self.join([before, *self.exits])
            self.exits = exits
            self.block(node.orelse)
        elif isinstance(node, (ast.Break, ast.Continue)):
            self.exits.append(self.env.copy())
            return False
        elif isinstance(node, (ast.Try, ast.TryStar)):
            normal = self.branch([*node.body, *node.orelse])
            arms = [normal] if normal is not None else []
            for handler in node.handlers:
                if handler.type:
                    self.expr(handler.type)
                branch = self.branch(handler.body)
                if branch is not None:
                    arms.append(branch)
            if arms:
                self.join(arms)
            return self.block(node.finalbody) and bool(arms)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                context = self.expr(item.context_expr)
                if item.optional_vars:
                    self.assign(item.optional_vars, self.operation("enter", [context]))
            return self.block(node.body)
        elif isinstance(node, ast.Match):
            self.expr(node.subject)
            arms = [self.env]
            for case in node.cases:
                if case.guard:
                    self.expr(case.guard)
                branch = self.branch(case.body)
                if branch is not None:
                    arms.append(branch)
            self.join(arms)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self.env[node.name] = self.unknown(node.name)
        else:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.expr):
                    self.expr(child)
            if isinstance(node, ast.Raise):
                return False
        return True


def analyze(index: SourceIndex, plan: dict, nodes: dict[str, list[ast.Call]]) -> None:
    types = FieldTypes(index)
    for name, body in plan["bodies"].items():
        definition = index.definitions[name]
        if isinstance(definition.node, ast.ClassDef):
            definition = index.definitions[f"{name}.__init__"]
        sites = dict(zip(nodes[name], body["calls"], strict=True))
        for ordinal, site in enumerate(body["calls"], 1):
            site["id"] = f"c{ordinal}"
        analysis = BodyAnalysis(index, definition, plan["definitions"], sites, types)
        body["flow"] = analysis.analyze(plan["definitions"][name])
        for site in body["calls"]:
            if "bindings" not in site:
                site["analysis_issue"] = "unsupported expression context"
