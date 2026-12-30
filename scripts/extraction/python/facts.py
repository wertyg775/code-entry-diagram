import ast
import builtins
from pathlib import Path
from typing import cast

from extraction.python.bindings import Bindings
from extraction.python.callbacks import callback_bindings
from extraction.python.dispatch import Dispatch
from extraction.python.index import (
    Definition,
    Function,
    SourceIndex,
    annotation,
    build_index,
    dotted,
)
from extraction.python.origins import Origins
from graph.builder import build_graph
from resolution.client import Client
from resolution.ty import TyResolver


def parameters(definition: Definition) -> list[dict]:
    args = cast(Function, definition.node).args
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + args.defaults
    result = []

    def add(arg: ast.arg, kind: str, default: ast.expr | None = None) -> None:
        if arg.arg == definition.receiver:
            return
        item = {"name": arg.arg, "type": annotation(arg.annotation), "kind": kind}
        if default is not None:
            item["default"] = ast.unparse(default)
        result.append(item)

    for arg, default in zip(positional, defaults):
        add(arg, "positional_only" if arg in args.posonlyargs else "positional", default)
    if args.vararg:
        add(args.vararg, "varargs")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        add(arg, "keyword_only", default)
    if args.kwarg:
        add(args.kwarg, "kwargs")
    return result


def _line_span(node: ast.AST) -> int | None:
    start = getattr(node, "lineno", None)
    end = getattr(node, "end_lineno", None)
    if start is not None and end is not None and end >= start:
        return end - start + 1
    return None


def signature(index: SourceIndex, definition: Definition) -> dict:
    node = definition.node
    if isinstance(node, ast.ClassDef):
        init = index.definitions.get(f"{definition.name}.__init__")
        result = {
            "kind": "constructor",
            "source": definition.source,
            "parameters": parameters(init) if init else None,
            "returns": node.name,
            "fields": index.fields[definition.name],
        }
        if (lines := _line_span(init.node if init else node)) is not None:
            result["lines"] = lines
        return result

    result = {
        "kind": "method" if definition.owner else "function",
        "source": definition.source,
        "async": isinstance(node, ast.AsyncFunctionDef),
        "parameters": parameters(definition),
        "returns": annotation(node.returns),
    }
    if (lines := _line_span(node)) is not None:
        result["lines"] = lines
    return result


class BodyVisitor(ast.NodeVisitor):
    def __init__(self, definition: Definition, resolver: TyResolver | None):
        self.definition = definition
        self.resolver = resolver
        self.calls = []
        self.returns = []
        self.fields = []
        self.locals = set()
        self.parameters = {}
        self.assignments = []

    def location(self, node: ast.expr | ast.stmt) -> str:
        return f"{self.definition.file}:{node.lineno}"

    def visit_FunctionDef(self, node):
        self.locals.add(node.name)

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_Lambda(self, node):
        for default in [*node.args.defaults, *node.args.kw_defaults]:
            if default is not None:
                self.visit(default)

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Store):
            self.locals.add(node.id)

    def visit_Assign(self, node):
        self.generic_visit(node)
        assignment = {
            "source": self.location(node),
            "targets": [ast.unparse(target) for target in node.targets],
            "expression": ast.unparse(node.value),
        }
        if self.resolver:
            inferred = {
                target.id: value
                for target in node.targets
                if isinstance(target, ast.Name)
                and (value := self.resolver.inferred_type(self.definition.file, target))
            }
            if inferred:
                assignment["inferred_types"] = inferred
        self.assignments.append(assignment)

    def visit_AnnAssign(self, node):
        self.generic_visit(node)
        self.assignments.append(
            {
                "source": self.location(node),
                "targets": [ast.unparse(node.target)],
                "type": annotation(node.annotation),
                "expression": ast.unparse(node.value) if node.value else None,
            }
        )

    def visit_Call(self, node):
        self.generic_visit(node)
        self.calls.append(node)

    def visit_Return(self, node):
        self.generic_visit(node)
        self.returns.append(
            {
                "source": self.location(node),
                "expression": ast.unparse(node.value) if node.value else "None",
            }
        )

    def visit_Attribute(self, node):
        self.generic_visit(node)
        self.fields.append(
            {
                "source": self.location(node),
                "expression": ast.unparse(node),
                "access": type(node.ctx).__name__,
            }
        )

    def resolve(self, index: SourceIndex, expression: ast.expr) -> tuple[str | None, str]:
        name = dotted(expression)
        if not name:
            return None, "dynamic"
        base, _, member = name.partition(".")
        if base in self.locals:
            return None, "local"
        if base == self.definition.receiver and member:
            method = f"{self.definition.owner}.{member}"
            if method in index.definitions:
                return method, "receiver"
        if base in self.parameters:
            declared = self.parameters[base]
            if member and declared:
                target = index.resolve(self.definition.module, f"{declared}.{member}")
                if target:
                    return target, "declared_receiver"
            return None, "parameter"
        target = index.resolve(self.definition.module, name)
        if target:
            return target, "static"
        binding = f"{self.definition.module}.{base}"
        if alias := index.aliases.get(binding):
            if alias.partition(".")[0] not in index.packages:
                return None, "external"
        elif (
            not member
            and base not in index.bindings[self.definition.module]
            and hasattr(builtins, base)
        ):
            return None, "builtin"
        return None, "unresolved"

    def collect(self, index: SourceIndex) -> dict:
        fn = cast(Function, self.definition.node)
        args = fn.args
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if arg:
                self.parameters[arg.arg] = dotted(arg.annotation) if arg.annotation else None
        for statement in fn.body:
            self.visit(statement)

        sites = []
        bindings = Bindings(index, self.definition)
        dispatch = Dispatch(index, self.definition)
        origins = Origins(index, self.definition)
        shadowed = self.locals.union(self.parameters)
        for node in self.calls:
            target, resolution = self.resolve(index, node.func)
            site = {
                "source": self.location(node),
                "callee": ast.unparse(node.func),
                "target": target,
                "resolution": resolution,
                "arguments": [ast.unparse(arg) for arg in (*node.args, *node.keywords)],
            }
            if resolution == "external" and (name := dotted(node.func)):
                alias = index.aliases.get(f"{self.definition.module}.{name.partition('.')[0]}")
                if alias:
                    site["boundary_group"] = alias.partition(".")[0]
            bindings.resolve(node, site)
            if self.resolver:
                self.resolver.resolve_call(self.definition.file, node.func, site)
            dispatch.annotate(node, site)
            origins.annotate(node, site)
            if site["target"] and (node.args or node.keywords):
                callbacks = callback_bindings(
                    index, self.definition, node, site["target"], shadowed
                )
                if callbacks:
                    site["callback_bindings"] = callbacks
            sites.append(site)
        return {
            "calls": sites,
            "assignments": self.assignments,
            "returns": self.returns,
            "accesses": self.fields,
        }


class PythonSource:
    language = "python"

    def __init__(
        self,
        root: Path,
        scope: Path,
        client: Client | None,
        *,
        planning: bool = False,
        call_nodes: dict[str, list[ast.Call]] | None = None,
    ):
        root = root.resolve()
        scope = (root / scope).resolve()
        self.index = build_index(root, scope)
        self.resolver = (
            TyResolver(client, root, self.index.definitions, scope) if client else None
        )
        self.planning = planning
        self.call_nodes = call_nodes

    @property
    def diagnostics(self) -> list[str]:
        return self.index.diagnostics

    def discover(self, entrypoints: tuple[str, ...]) -> list[dict]:
        from extraction.python.discovery import discover

        return discover(self.index, entrypoints)

    def classify_unresolved(self, site: dict) -> tuple[str, str]:
        resolution = site["resolution"]
        if resolution == "external":
            return "boundary", (
                "external definition" if site.get("evidence") else "import outside scope"
            )
        if resolution == "external_receiver":
            return "boundary", "external return type"
        if resolution == "external_factory":
            return "boundary", "external factory result"
        if resolution == "builtin":
            return "excluded", "built-in"
        return "unresolved", resolution

    def is_leaf(self, name: str, definition: dict, reason: str) -> bool:
        return definition.get("kind") == "constructor" and definition.get("parameters") is None

    def analyze_dataflow(self, plan_result: dict) -> None:
        if self.call_nodes is None:
            raise ValueError(
                "PythonSource must be created with call_nodes for data-flow analysis"
            )
        from extraction.python.dataflow import analyze

        analyze(self.index, plan_result, self.call_nodes)

    def signature(self, name: str) -> dict:
        return signature(self.index, self.index.definitions[name])

    def boundary(self, name: str) -> str | None:
        definition = self.index.definitions[name]
        if isinstance(definition.node, ast.ClassDef):
            definition = self.index.definitions.get(f"{name}.__init__")
            if definition is None:
                return "no declared initializer"
        if not self.planning:
            return None
        node = definition.node
        if any(
            (dotted(d) or "").split(".")[-1] == "abstractmethod" for d in node.decorator_list
        ):
            return "abstract declaration"
        if definition.owner:
            owner = self.index.definitions[definition.owner].node
            if any((dotted(base) or "").split(".")[-1] == "Protocol" for base in owner.bases):
                return "protocol declaration"
        if all(
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and (stmt.value.value is Ellipsis or isinstance(stmt.value.value, str))
            for stmt in node.body
        ):
            return "declaration without implementation"
        return None

    def body(self, name: str) -> dict:
        definition = self.index.definitions[name]
        if isinstance(definition.node, ast.ClassDef):
            definition = self.index.definitions[f"{name}.__init__"]
        visitor = BodyVisitor(definition, self.resolver)
        body = visitor.collect(self.index)
        if self.call_nodes is not None:
            self.call_nodes[name] = visitor.calls
        return body


def extract(
    root: Path, scope: Path, entrypoint: str, depth: int, *, client: Client | None = None
) -> dict:
    source = PythonSource(root, scope, client)
    entry = source.index.entrypoint(entrypoint)
    graph = build_graph(source, [entry], depth)
    return {
        "language": "python",
        "entrypoint": entry,
        "definitions": graph.definitions,
        "bodies": graph.bodies,
        "diagnostics": source.index.diagnostics,
    }
