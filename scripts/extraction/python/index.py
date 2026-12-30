import ast
import os
import tokenize
from dataclasses import dataclass, field
from pathlib import Path

Function = ast.FunctionDef | ast.AsyncFunctionDef


def annotation(node: ast.expr | None) -> str:
    if node is None:
        return "unresolved"
    return ast.unparse(node)


def dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        if base:
            return f"{base}.{node.attr}"
    return None


def imports(body: list[ast.stmt], package: str) -> dict[str, str]:
    bindings = {}
    for node in body:
        if isinstance(node, ast.Import):
            for item in node.names:
                base = item.name.split(".")[0]
                bindings[item.asname or base] = item.name if item.asname else base
        elif isinstance(node, ast.ImportFrom):
            prefix = node.module or ""
            if node.level:
                parts = package.split(".") if package else []
                if node.level > len(parts):
                    continue
                prefix = ".".join(filter(None, [*parts[: len(parts) + 1 - node.level], prefix]))
            for item in node.names:
                if item.name != "*":
                    bindings[item.asname or item.name] = f"{prefix}.{item.name}"
    return bindings


@dataclass
class Definition:
    name: str
    node: Function | ast.ClassDef
    module: str
    file: str
    owner: str | None = None

    @property
    def source(self) -> str:
        return f"{self.file}:{self.node.lineno}"

    @property
    def receiver(self) -> str | None:
        if self.owner is None or isinstance(self.node, ast.ClassDef):
            return None
        if any(dotted(item) == "staticmethod" for item in self.node.decorator_list):
            return None
        args = self.node.args.posonlyargs or self.node.args.args
        return args[0].arg if args else None


@dataclass
class SourceIndex:
    definitions: dict[str, Definition] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    fields: dict[str, dict[str, str]] = field(default_factory=dict)
    diagnostics: list[str] = field(default_factory=list)
    packages: set[str] = field(default_factory=set)
    bindings: dict[str, set[str]] = field(default_factory=dict)
    factories: dict[str, str] = field(default_factory=dict)
    exports: dict[str, dict[str, str]] = field(default_factory=dict)
    package: str | None = None

    def add_module(self, path: Path, root: Path, base: Path) -> None:
        file = path.relative_to(root).as_posix()
        relative = path.relative_to(base).with_suffix("")
        package_file = relative.name == "__init__"
        module = ".".join(relative.parent.parts if package_file else relative.parts)
        package = module if package_file else module.rpartition(".")[0]

        try:
            with tokenize.open(path) as stream:
                tree = ast.parse(stream.read(), filename=file)
        except (SyntaxError, UnicodeError) as error:
            self.diagnostics.append(f"{file}: {error}")
            return

        self.packages.add(module.partition(".")[0])
        self.bindings[module] = set()
        for node in tree.body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                binding = f"{module}.{target.id}"
                if target.id in self.bindings[module]:
                    self.factories.pop(binding, None)
                elif isinstance(node.value, ast.Call) and (factory := dotted(node.value.func)):
                    self.factories[binding] = factory
                self.bindings[module].add(target.id)
                if target.id != "__all__":
                    continue
                if not isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
                    self.diagnostics.append(f"{file}:{node.lineno}: dynamic __all__")
                    continue
                if not isinstance(node, ast.AugAssign):
                    self.exports[module] = {}
                exports = self.exports.setdefault(module, {})
                for item in node.value.elts:
                    if isinstance(item, ast.Constant) and isinstance(item.value, str):
                        exports[item.value] = f"{file}:{item.lineno}"
                    else:
                        self.diagnostics.append(f"{file}:{item.lineno}: dynamic export")

        for local, target in imports(tree.body, package).items():
            self.aliases[f"{module}.{local}"] = target

        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            name = f"{module}.{node.name}"
            self.definitions[name] = Definition(name, node, module, file)
            if isinstance(node, ast.ClassDef):
                self.add_class(node, name, module, file)

    def add_class(self, node: ast.ClassDef, name: str, module: str, file: str) -> None:
        fields = {}
        for item in node.body:
            if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                fields[item.target.id] = annotation(item.annotation)
            elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                method = f"{name}.{item.name}"
                self.definitions[method] = Definition(method, item, module, file, name)
                if any(dotted(d) == "property" for d in item.decorator_list):
                    fields[item.name] = annotation(item.returns)
        self.fields[name] = fields

    def resolve(self, module: str, name: str) -> str | None:
        candidate = f"{module}.{name}"
        seen = set()
        while candidate not in self.definitions:
            prefix = candidate
            while prefix and prefix not in self.aliases:
                prefix = prefix.rpartition(".")[0]
            if not prefix or prefix in seen:
                return None
            seen.add(prefix)
            candidate = self.aliases[prefix] + candidate[len(prefix) :]
        return candidate

    def entrypoint(self, query: str) -> str:
        if query in self.definitions:
            return query
        module, _, symbol = query.rpartition(".")
        if alias := self.resolve(module or self.package or "", symbol):
            return alias
        matches = sorted(name for name in self.definitions if name.endswith(f".{query}"))
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ValueError(f"Ambiguous entrypoint {query}: {', '.join(matches)}")
        raise ValueError(f"Unknown entrypoint {query}")


def build_index(root: Path, scope: Path) -> SourceIndex:
    if not scope.is_relative_to(root) or not scope.is_dir():
        raise ValueError(f"Expected a Python source directory under {root}: {scope}")

    index = SourceIndex()
    if (scope / "__init__.py").is_file():
        index.package = scope.name
    base = scope.parent if index.package else scope
    for directory, dirs, files in os.walk(scope):
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d not in {"__pycache__", "venv", "node_modules"}
        )
        for file in sorted(files):
            path = Path(directory) / file
            if file.endswith(".py") and not path.is_symlink():
                index.add_module(path, root, base)
    return index
