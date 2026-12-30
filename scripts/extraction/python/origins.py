import ast

from extraction.python.index import Definition, SourceIndex, dotted


def _import(index: SourceIndex, module: str, name: str) -> str | None:
    head, _, member = name.partition(".")
    alias = index.aliases.get(f"{module}.{head}")
    if alias and alias.partition(".")[0] not in index.packages:
        return f"{alias}.{member}" if member else alias
    return None


def _factory_result(index: SourceIndex, module: str, name: str) -> str | None:
    target = index.resolve(module, name)
    if not target:
        return None
    factory = index.definitions[target]
    if isinstance(factory.node, ast.ClassDef) or not factory.node.returns:
        return None
    annotation = dotted(factory.node.returns)
    if annotation:
        return _import(index, factory.module, annotation)
    return None


def _assignments(fn: Definition, index: SourceIndex, *, fields: bool) -> dict[str, str]:
    origins = {}
    seen = set()
    for stmt in fn.node.body:
        if isinstance(stmt, ast.Assign):
            targets = stmt.targets
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
            targets = [stmt.target]
        else:
            continue
        for target in targets:
            if fields:
                if not isinstance(target, ast.Attribute) or dotted(target.value) != fn.receiver:
                    continue
                key = target.attr
            elif isinstance(target, ast.Name):
                key = target.id
            else:
                continue
            if key in seen:
                origins.pop(key, None)
                continue
            seen.add(key)
            if (
                isinstance(stmt.value, ast.Call)
                and (factory := dotted(stmt.value.func))
                and (origin := _factory_result(index, fn.module, factory))
            ):
                origins[key] = origin
    return origins


class Origins:
    def __init__(self, index: SourceIndex, definition: Definition):
        self.index = index
        self.definition = definition
        self.locals = _assignments(definition, index, fields=False)
        init = index.definitions.get(f"{definition.owner}.__init__")
        self.fields = _assignments(init, index, fields=True) if init else {}

    def annotate(self, node: ast.Call, site: dict) -> None:
        if (
            site["target"]
            or site.get("candidates")
            or site["resolution"] not in {"parameter", "local", "unresolved"}
        ):
            return
        if not isinstance(node.func, ast.Attribute):
            return
        receiver = dotted(node.func.value)
        if not receiver:
            return
        base, _, member = receiver.partition(".")
        origin = None
        if base == self.definition.receiver:
            origin = self.fields.get(member)
        elif not member and site["resolution"] == "local":
            origin = self.locals.get(base)
        elif not member and site["resolution"] == "unresolved":
            module = self.definition.module
            factory = self.index.factories.get(f"{module}.{base}")
            if factory and (external := _import(self.index, module, factory)):
                site.update(resolution="external_factory", evidence=[external])
                return
        if origin:
            site.update(resolution="external_receiver", evidence=[origin])
