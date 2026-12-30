import ast

from extraction.python.index import SourceIndex


def discover(index: SourceIndex, queries: tuple[str, ...]) -> list[dict]:
    roots = {}

    def register(name: str, reason: str, evidence: str) -> None:
        roots.setdefault(name, {"name": name, "reason": reason, "source": evidence})

    if queries:
        for query in queries:
            name = index.entrypoint(query)
            register(name, f"explicit: {query}", index.definitions[name].source)
        return list(roots.values())

    package = index.package
    modules = [package] if package in index.exports else index.exports
    for module in modules:
        for alias, location in index.exports[module].items():
            name = index.resolve(module, alias)
            if name and not isinstance(index.definitions[name].node, ast.ClassDef):
                register(name, f"__all__: {alias}", location)

    if package not in index.exports:
        for name, definition in index.definitions.items():
            if definition.owner or isinstance(definition.node, ast.ClassDef):
                continue
            if definition.module in index.exports or definition.node.name.startswith("_"):
                continue
            if any(part.startswith("_") for part in definition.module.split(".")):
                continue
            register(name, "public module function", definition.source)

    if not roots:
        raise ValueError("No public function roots found. Specify --entrypoint explicitly.")
    return list(roots.values())
