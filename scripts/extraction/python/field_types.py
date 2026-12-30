import ast
from functools import lru_cache

from extraction.python.bindings import hierarchy
from extraction.python.index import SourceIndex, dotted

_MAPPINGS = {
    "dict",
    "builtins.dict",
    "typing.Dict",
    "typing.Mapping",
    "typing.MutableMapping",
    "collections.abc.Mapping",
    "collections.abc.MutableMapping",
    "collections.defaultdict",
    "typing.DefaultDict",
    "collections.OrderedDict",
    "typing.OrderedDict",
}
_SEQUENCES = {
    "list",
    "builtins.list",
    "typing.List",
    "typing.Sequence",
    "typing.MutableSequence",
    "collections.abc.Sequence",
    "collections.abc.MutableSequence",
    "collections.deque",
    "typing.Deque",
}
_ITERABLES = {
    "set",
    "frozenset",
    "builtins.set",
    "builtins.frozenset",
    "typing.Set",
    "typing.FrozenSet",
    "typing.Iterable",
    "typing.Iterator",
    "typing.Collection",
    "collections.abc.Iterable",
    "collections.abc.Iterator",
    "collections.abc.Collection",
    "collections.abc.Set",
}


@lru_cache(maxsize=512)
def _parse(text: str) -> ast.expr | None:
    try:
        return ast.parse(text, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        return None


def _arguments(node: ast.Subscript) -> list[ast.expr]:
    return node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]


def _tuple_item(items: list[ast.expr], index: int | None) -> str:
    if len(items) == 2 and isinstance(items[1], ast.Constant) and items[1].value is Ellipsis:
        return ast.unparse(items[0])
    if not items or any(isinstance(item, ast.Starred) for item in items):
        return "unresolved"
    if index is not None:
        return ast.unparse(items[index]) if -len(items) <= index < len(items) else "unresolved"
    first = ast.unparse(items[0])
    return first if all(ast.unparse(item) == first for item in items[1:]) else "unresolved"


class FieldTypes:
    def __init__(self, index: SourceIndex):
        self.index = index
        self.orders: dict[str, tuple[str, ...]] = {}

    def _generic(self, module: str, node: ast.Subscript) -> str:
        name = dotted(node.value)
        if not name:
            return ""
        root, dot, rest = name.partition(".")
        binding = f"{module}.{root}"
        if binding in self.index.definitions or root in self.index.bindings.get(module, ()):
            return ""
        return self.index.aliases.get(binding, root) + dot + rest

    def _receiver(self, module: str, text: str) -> ast.expr | None:
        node = _parse(text)
        while node:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                node = _parse(node.value)
                continue
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
                alternatives = [node.left, node.right]
            elif isinstance(node, ast.Subscript):
                generic = self._generic(module, node)
                if generic == "typing.Optional":
                    node = node.slice
                    continue
                if generic != "typing.Union":
                    break
                alternatives = _arguments(node)
            else:
                break
            members = [
                item
                for item in alternatives
                if not (isinstance(item, ast.Constant) and item.value is None)
            ]
            if len(members) != 1:
                return None
            node = members[0]
        return node

    def field(self, module: str, annotation: str, name: str) -> tuple[str, str]:
        unknown = module, "unresolved"
        node = self._receiver(module, annotation)
        if isinstance(node, ast.Subscript):
            node = node.value
        if not node or not (path := dotted(node)):
            return unknown
        if path.partition(".")[0] in self.index.bindings.get(module, ()):
            return unknown
        owner = self.index.resolve(module, path)
        if not owner or owner not in self.index.fields:
            return unknown
        if owner not in self.orders:
            self.orders[owner] = hierarchy(self.index, owner)
        for base in self.orders[owner]:
            if base not in self.index.fields:
                break
            definition = self.index.definitions[base]
            if name in self.index.fields[base]:
                text = self.index.fields[base][name]
                return (definition.module, text) if text != "unresolved" else unknown
            if f"{base}.{name}" in self.index.definitions or any(
                isinstance(stmt, ast.Assign)
                and any(dotted(target) == name for target in stmt.targets)
                for stmt in definition.node.body
            ):
                break
        return unknown

    def element(
        self, module: str, annotation: str, *, index: int | None = None, iterate: bool = False
    ) -> tuple[str, str]:
        unknown = module, "unresolved"
        node = self._receiver(module, annotation)
        if not isinstance(node, ast.Subscript):
            return unknown
        generic = self._generic(module, node)
        items = _arguments(node)
        if generic in {"tuple", "builtins.tuple", "typing.Tuple"}:
            return module, _tuple_item(items, None if iterate else index)
        if generic in _MAPPINGS and len(items) == 2:
            return module, ast.unparse(items[0 if iterate else 1])
        if len(items) == 1 and (generic in _SEQUENCES or iterate and generic in _ITERABLES):
            return module, ast.unparse(items[0])
        return unknown
