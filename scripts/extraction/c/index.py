import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

try:
    import tree_sitter_c
    from tree_sitter import Language, Node, Parser
except ImportError as error:
    raise ValueError(
        "C extraction requires tree-sitter and tree-sitter-c. Run with: "
        "--with tree-sitter==0.27.0 --with tree-sitter-c==0.24.2"
    ) from error

_IGNORED_DIRS = {"__pycache__", "venv", "node_modules", "target", "build", "dist"}
_CONTAINER_NODES = {
    "translation_unit",
    "preproc_ifdef",
    "preproc_if",
    "preproc_else",
    "preproc_elif",
    "linkage_specification",
}
_C_LANGUAGE = Language(tree_sitter_c.language())


def _text(node: Node | None, source: bytes) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace").strip()


def _unit_name(path: Path, scope: Path) -> str:
    rel = path.relative_to(scope)
    parts = list(rel.parts)
    stem = Path(parts[-1]).stem
    suffix = Path(parts[-1]).suffix.lower()
    parts[-1] = f"{stem}_h" if suffix == ".h" else stem
    return ".".join(parts)


def _find_inner_func(node: Node) -> tuple[Node | None, Node | None]:
    current: Node | None = node
    while current is not None:
        if current.type == "function_declarator":
            inner = current.child_by_field_name("declarator")
            if inner is not None and inner.type == "identifier":
                return inner, current.child_by_field_name("parameters")
            current = inner
            continue
        if current.type in {"pointer_declarator", "parenthesized_declarator"}:
            current = current.child_by_field_name("declarator") or next(
                (c for c in current.named_children if "declarator" in c.type), None
            )
            continue
        break
    return None, None


def _func_name_and_params(
    declarator: Node | None, source: bytes
) -> tuple[str | None, Node | None]:
    if declarator is None:
        return None, None
    name_node, params = _find_inner_func(declarator)
    if name_node is not None:
        return _text(name_node, source), params
    return None, None


def _is_fn_ptr_declarator(node: Node | None) -> bool:
    if node is None:
        return False
    if node.type == "function_declarator":
        inner = node.child_by_field_name("declarator")
        if inner is not None and inner.type == "parenthesized_declarator":
            return True
    return any(_is_fn_ptr_declarator(child) for child in node.named_children)


def _param_name(node: Node | None, source: bytes) -> str | None:
    if node is None:
        return None
    if node.type == "identifier":
        return _text(node, source)
    if node.type == "function_declarator":
        return _param_name(node.child_by_field_name("declarator"), source)
    for child in node.named_children:
        if child.type in {
            "identifier",
            "pointer_declarator",
            "parenthesized_declarator",
            "array_declarator",
            "function_declarator",
        }:
            found = _param_name(child, source)
            if found:
                return found
    return None


def _extract_struct_type(
    node: Node | None, source: bytes, typedefs: dict[str, str]
) -> str | None:
    if node is None:
        return None
    if node.type == "struct_specifier":
        name_node = node.child_by_field_name("name")
        return _text(name_node, source) if name_node else None
    if node.type == "type_identifier":
        name = _text(node, source)
        return typedefs.get(name, name)
    return None


def _parse_parameters(
    params_node: Node | None, source: bytes, typedefs: dict[str, str]
) -> list[dict]:
    if params_node is None:
        return []
    result: list[dict] = []
    for child in params_node.named_children:
        if child.type == "variadic_parameter":
            result.append({"name": "...", "type": "...", "kind": "variadic"})
            continue
        if child.type != "parameter_declaration":
            continue
        raw = _text(child, source)
        if raw == "void":
            continue
        declarator = child.child_by_field_name("declarator")
        type_node = child.child_by_field_name("type")
        name = _param_name(declarator, source) or ""
        is_fn_ptr = _is_fn_ptr_declarator(declarator)
        item: dict = {
            "name": name,
            "type": _text(type_node, source) or "unresolved",
            "kind": "positional",
        }
        if is_fn_ptr:
            item["fn_ptr"] = True
            item["type"] = raw
        elif struct_type := _extract_struct_type(type_node, source, typedefs):
            item["struct_type"] = struct_type
        result.append(item)
    return result


def _has_storage(node: Node, source: bytes, keyword: str) -> bool:
    return any(
        child.type == "storage_class_specifier" and _text(child, source) == keyword
        for child in node.children
    )


def _return_type(node: Node, source: bytes) -> str:
    type_node = node.child_by_field_name("type")
    base = _text(type_node, source) or "int"
    declarator = node.child_by_field_name("declarator")
    stars = ""
    current = declarator
    while current is not None and current.type == "pointer_declarator":
        stars += "*"
        current = current.child_by_field_name("declarator")
    return f"{base} {stars}".strip() if stars else base


@dataclass
class CDefinition:
    name: str
    short_name: str
    kind: str  # "function" | "declaration" | "macro"
    file: str
    unit: str
    line: int
    end_line: int
    static: bool = False
    inline: bool = False
    returns: str = "void"
    parameters: list[dict] | None = None
    body_node: Node | None = None
    source_bytes: bytes = b""

    @property
    def source(self) -> str:
        return f"{self.file}:{self.line}"

    @property
    def lines(self) -> int:
        return max(1, self.end_line - self.line + 1)


@dataclass
class CSourceIndex:
    definitions: dict[str, CDefinition] = field(default_factory=dict)
    file_defs: dict[str, dict[str, list[str]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(list))
    )
    global_defs: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    header_defs: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    declarations: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    macros: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    typedefs: dict[str, str] = field(default_factory=dict)
    includes: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    ops_entries: list[tuple[str, str | None, str, str]] = field(default_factory=list)
    ops_by_type_field: dict[tuple[str, str], list[str]] = field(
        default_factory=lambda: defaultdict(list)
    )
    ops_by_field: dict[str, dict[str, list[str]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(list))
    )
    diagnostics: list[str] = field(default_factory=list)
    _trees: list[object] = field(default_factory=list)

    def _register_name(self, unit: str, short_name: str, line: int) -> str:
        candidate = f"{unit}.{short_name}"
        if candidate not in self.definitions:
            return candidate
        return f"{unit}.{short_name}__L{line}"

    def add_file(self, path: Path, root: Path, scope: Path, parser: Parser) -> None:
        rel_file = path.relative_to(root).as_posix()
        unit = _unit_name(path, scope)
        try:
            data = path.read_bytes()
        except OSError as error:
            self.diagnostics.append(f"{rel_file}: {error}")
            return

        tree = parser.parse(data)
        self._trees.append(tree)
        self._walk_top_level(tree.root_node, data, rel_file, unit)

    def _walk_top_level(self, node: Node, source: bytes, file: str, unit: str) -> None:
        for child in node.named_children:
            if child.type in _CONTAINER_NODES:
                self._walk_top_level(child, source, file, unit)
            elif child.type == "preproc_include":
                path_node = child.child_by_field_name("path")
                if path_node is not None:
                    raw = _text(path_node, source).strip('<>"')
                    if raw:
                        self.includes[file].append(raw)
            elif child.type == "type_definition":
                self._record_typedef(child, source)
            elif child.type == "preproc_function_def":
                self._record_macro(child, source, file, unit)
            elif child.type == "function_definition":
                self._record_function(child, source, file, unit)
            elif child.type == "declaration":
                self._record_declaration(child, source, file, unit)

    def _record_typedef(self, node: Node, source: bytes) -> None:
        type_node = node.child_by_field_name("type")
        declarator = node.child_by_field_name("declarator")
        if type_node is not None and type_node.type == "struct_specifier" and declarator:
            struct_name_node = type_node.child_by_field_name("name")
            if struct_name_node is not None and declarator.type == "type_identifier":
                self.typedefs[_text(declarator, source)] = _text(struct_name_node, source)

    def _record_macro(self, node: Node, source: bytes, file: str, unit: str) -> None:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return
        short = _text(name_node, source)
        if not short:
            return
        line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        params_node = node.child_by_field_name("parameters")
        params = (
            [
                {"name": _text(p, source), "type": "macro_arg", "kind": "positional"}
                for p in params_node.named_children
            ]
            if params_node
            else []
        )
        full = self._register_name(unit, short, line)
        defn = CDefinition(
            name=full,
            short_name=short,
            kind="macro",
            file=file,
            unit=unit,
            line=line,
            end_line=end_line,
            returns="macro",
            parameters=params,
            source_bytes=source,
        )
        self.definitions[full] = defn
        self.macros[short].append(full)

    def _record_function(self, node: Node, source: bytes, file: str, unit: str) -> None:
        declarator = node.child_by_field_name("declarator")
        short, params_node = _func_name_and_params(declarator, source)
        if not short:
            return
        line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        is_static = _has_storage(node, source, "static")
        is_inline = _has_storage(node, source, "inline")
        full = self._register_name(unit, short, line)
        defn = CDefinition(
            name=full,
            short_name=short,
            kind="function",
            file=file,
            unit=unit,
            line=line,
            end_line=end_line,
            static=is_static,
            inline=is_inline,
            returns=_return_type(node, source),
            parameters=_parse_parameters(params_node, source, self.typedefs),
            body_node=node.child_by_field_name("body"),
            source_bytes=source,
        )
        self.definitions[full] = defn
        self.file_defs[file][short].append(full)
        if file.endswith(".h"):
            self.header_defs[short].append(full)
        elif not is_static:
            self.global_defs[short].append(full)

    def _record_declaration(self, node: Node, source: bytes, file: str, unit: str) -> None:
        type_node = node.child_by_field_name("type")
        struct_type = _extract_struct_type(type_node, source, self.typedefs)

        for child in node.named_children:
            if child.type == "init_declarator":
                value = child.child_by_field_name("value")
                decl = child.child_by_field_name("declarator")
                if value is not None and value.type == "initializer_list":
                    # Macro-wrapped definitions like DEFINE_SCHED_CLASS(fair) = { ... }
                    # parse with a parenthesized_declarator and hide the true struct type.
                    effective_type = (
                        None
                        if decl is not None and decl.type == "parenthesized_declarator"
                        else struct_type
                    )
                    self._record_ops_initializer(value, source, file, effective_type)
            elif child.type in {"function_declarator", "pointer_declarator"}:
                short, params_node = _func_name_and_params(child, source)
                if not short:
                    continue
                line = node.start_point.row + 1
                end_line = node.end_point.row + 1
                full = self._register_name(unit, short, line)
                defn = CDefinition(
                    name=full,
                    short_name=short,
                    kind="declaration",
                    file=file,
                    unit=unit,
                    line=line,
                    end_line=end_line,
                    static=_has_storage(node, source, "static"),
                    inline=_has_storage(node, source, "inline"),
                    returns=_return_type(node, source),
                    parameters=_parse_parameters(params_node, source, self.typedefs),
                    source_bytes=source,
                )
                self.definitions[full] = defn
                self.declarations[short].append(full)

    def _record_ops_initializer(
        self, init_list: Node, source: bytes, file: str, struct_type: str | None
    ) -> None:
        for item in init_list.named_children:
            if item.type != "initializer_pair":
                continue
            designator = item.child_by_field_name("designator")
            value = item.child_by_field_name("value")
            if designator is None or value is None:
                continue
            if designator.type != "field_designator":
                continue
            field_name = _text(designator, source).lstrip(".")
            # Accept plain identifier or &identifier
            target_ident = None
            if value.type == "identifier":
                target_ident = _text(value, source)
            elif value.type == "pointer_expression" and value.named_children:
                arg = value.named_children[0]
                if arg.type == "identifier":
                    target_ident = _text(arg, source)
            if field_name and target_ident:
                self.ops_entries.append((file, struct_type, field_name, target_ident))

    def finalize_ops_tables(self) -> None:
        """Resolve designated-initializer function pointers to indexed definitions."""
        for file, struct_type, field_name, ident in self.ops_entries:
            resolved = self.resolve_symbol_in_file(file, ident)
            if len(resolved) != 1:
                continue
            target = resolved[0]
            if self.definitions[target].kind != "function":
                continue
            label = struct_type or "macro"
            if struct_type and target not in self.ops_by_type_field[(struct_type, field_name)]:
                self.ops_by_type_field[(struct_type, field_name)].append(target)
            if target not in self.ops_by_field[field_name][label]:
                self.ops_by_field[field_name][label].append(target)
        for values in self.ops_by_type_field.values():
            values.sort()
        for by_struct in self.ops_by_field.values():
            for values in by_struct.values():
                values.sort()

    def resolve_symbol_in_file(self, file: str, name: str) -> list[str]:
        """Resolve a C identifier following translation-unit linkage rules."""
        local = self.file_defs.get(file, {}).get(name, [])
        if local:
            return sorted(local)
        glob = self.global_defs.get(name, [])
        if glob:
            return sorted(glob)
        header = self.header_defs.get(name, [])
        if header:
            included = self.includes.get(file, [])
            matching = [
                sym
                for sym in header
                if any(self.definitions[sym].file.endswith(inc) for inc in included)
            ]
            return sorted(matching or header)
        macros = self.macros.get(name, [])
        if macros:
            return sorted(macros)
        decls = self.declarations.get(name, [])
        if decls:
            return sorted(decls)
        return []

    def entrypoint(self, query: str) -> str:
        if query in self.definitions:
            return query
        # Prefer actual function definitions over declarations/macros when matching short names
        func_matches = sorted(
            name
            for name, defn in self.definitions.items()
            if defn.kind == "function"
            and (defn.short_name == query or name.endswith(f".{query}"))
        )
        if len(func_matches) == 1:
            return func_matches[0]
        if len(func_matches) > 1:
            raise ValueError(f"Ambiguous entrypoint {query}: {', '.join(func_matches)}")

        all_matches = sorted(
            name
            for name, defn in self.definitions.items()
            if defn.short_name == query or name.endswith(f".{query}")
        )
        if len(all_matches) == 1:
            return all_matches[0]
        if all_matches:
            raise ValueError(f"Ambiguous entrypoint {query}: {', '.join(all_matches)}")
        raise ValueError(f"Unknown entrypoint {query}")


def build_c_index(root: Path, scope: Path) -> CSourceIndex:
    if not scope.is_relative_to(root) or not scope.exists():
        raise ValueError(f"Expected a C source path under {root}: {scope}")

    index = CSourceIndex()
    parser = Parser(_C_LANGUAGE)
    base = scope.parent if scope.is_file() else scope

    if scope.is_file():
        if scope.suffix.lower() in {".c", ".h"} and not scope.is_symlink():
            index.add_file(scope, root, base, parser)
    else:
        for directory, dirs, files in os.walk(scope):
            dirs[:] = sorted(
                d for d in dirs if not d.startswith(".") and d not in _IGNORED_DIRS
            )
            for filename in sorted(files):
                path = Path(directory) / filename
                if path.suffix.lower() in {".c", ".h"} and not path.is_symlink():
                    index.add_file(path, root, base, parser)

    index.finalize_ops_tables()
    return index
