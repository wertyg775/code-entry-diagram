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
_TOP_LEVEL_CONTAINERS = {
    "translation_unit",
    "preproc_ifdef",
    "preproc_if",
    "preproc_else",
    "preproc_elif",
    "linkage_specification",
}
_DECLARATOR_NODE_TYPES = {
    "identifier",
    "pointer_declarator",
    "parenthesized_declarator",
    "array_declarator",
    "function_declarator",
}
_C_LANGUAGE = Language(tree_sitter_c.language())


def node_text(node: Node | None, source: bytes) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace").strip()


def _translation_unit_name(file_path: Path, scope: Path) -> str:
    relative_path = file_path.relative_to(scope)
    parts = list(relative_path.parts)
    filename = Path(parts[-1])

    stem = filename.stem
    suffix = filename.suffix.lower()
    parts[-1] = f"{stem}_h" if suffix == ".h" else stem
    return ".".join(parts)


def _find_function_declarator(node: Node) -> tuple[Node | None, Node | None]:
    """Walk nested pointer/parenthesized declarators to find (name_node, parameter_list)."""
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
                (child for child in current.named_children if "declarator" in child.type),
                None,
            )
            continue

        break

    return None, None


def _extract_function_name_and_params(
    declarator: Node | None, source: bytes
) -> tuple[str | None, Node | None]:
    if declarator is None:
        return None, None

    name_node, parameters_node = _find_function_declarator(declarator)
    if name_node is None:
        return None, None

    return node_text(name_node, source), parameters_node


def is_function_pointer_declarator(node: Node | None) -> bool:
    if node is None:
        return False

    if node.type == "function_declarator":
        inner = node.child_by_field_name("declarator")
        if inner is not None and inner.type == "parenthesized_declarator":
            return True

    return any(is_function_pointer_declarator(child) for child in node.named_children)


def extract_declarator_name(node: Node | None, source: bytes) -> str | None:
    if node is None:
        return None

    if node.type == "identifier":
        return node_text(node, source)

    if node.type == "function_declarator":
        return extract_declarator_name(node.child_by_field_name("declarator"), source)

    for child in node.named_children:
        if child.type in _DECLARATOR_NODE_TYPES:
            found = extract_declarator_name(child, source)
            if found:
                return found

    return None


def extract_struct_type(
    node: Node | None, source: bytes, typedefs: dict[str, str]
) -> str | None:
    if node is None:
        return None

    if node.type == "struct_specifier":
        name_node = node.child_by_field_name("name")
        return node_text(name_node, source) if name_node else None

    if node.type == "type_identifier":
        type_name = node_text(node, source)
        return typedefs.get(type_name, type_name)

    return None


def _parse_parameters(
    parameters_node: Node | None, source: bytes, typedefs: dict[str, str]
) -> list[dict]:
    if parameters_node is None:
        return []

    parsed: list[dict] = []
    for child in parameters_node.named_children:
        if child.type == "variadic_parameter":
            parsed.append({"name": "...", "type": "...", "kind": "variadic"})
            continue

        if child.type != "parameter_declaration":
            continue

        raw_parameter = node_text(child, source)
        if raw_parameter == "void":
            continue

        declarator = child.child_by_field_name("declarator")
        type_node = child.child_by_field_name("type")
        param_name = extract_declarator_name(declarator, source) or ""

        entry: dict = {
            "name": param_name,
            "type": node_text(type_node, source) or "unresolved",
            "kind": "positional",
        }
        if is_function_pointer_declarator(declarator):
            entry["fn_ptr"] = True
            entry["type"] = raw_parameter
        elif struct_type := extract_struct_type(type_node, source, typedefs):
            entry["struct_type"] = struct_type

        parsed.append(entry)

    return parsed


def _has_storage_specifier(node: Node, source: bytes, keyword: str) -> bool:
    return any(
        child.type == "storage_class_specifier" and node_text(child, source) == keyword
        for child in node.children
    )


def _extract_return_type(node: Node, source: bytes) -> str:
    type_node = node.child_by_field_name("type")
    base_type = node_text(type_node, source) or "int"

    stars = ""
    current = node.child_by_field_name("declarator")
    while current is not None and current.type == "pointer_declarator":
        stars += "*"
        current = current.child_by_field_name("declarator")

    return f"{base_type} {stars}".strip() if stars else base_type


_INVALID_SIGNATURE_TOKENS = (";", "}", "->", "=")


def _has_corrupted_signature(function_node: Node, source: bytes) -> bool:
    """Reject error-recovered fragments (e.g. loop macros) misparsed as functions."""
    body_node = function_node.child_by_field_name("body")
    body_start = body_node.start_byte if body_node is not None else function_node.end_byte

    for child in function_node.named_children:
        if child.end_byte > body_start:
            continue
        if child.type == "ERROR":
            fragment = node_text(child, source)
            if any(token in fragment for token in _INVALID_SIGNATURE_TOKENS):
                return True

    return False


def _format_guard_condition(guards: tuple[str, ...]) -> str | None:
    if not guards:
        return None
    return " && ".join(guards)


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
    guard: str | None = None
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
    _pending_prototypes: list[CDefinition] = field(default_factory=list)
    _parsed_trees: list[object] = field(default_factory=list)

    def _allocate_qualified_name(self, unit: str, short_name: str, line: int) -> str:
        candidate = f"{unit}.{short_name}"
        if candidate not in self.definitions:
            return candidate
        return f"{unit}.{short_name}__L{line}"

    def add_file(self, file_path: Path, root: Path, scope: Path, parser: Parser) -> None:
        relative_file = file_path.relative_to(root).as_posix()
        unit = _translation_unit_name(file_path, scope)

        try:
            source_bytes = file_path.read_bytes()
        except OSError as error:
            self.diagnostics.append(f"{relative_file}: {error}")
            return

        tree = parser.parse(source_bytes)
        self._parsed_trees.append(tree)
        self._walk_top_level(tree.root_node, source_bytes, relative_file, unit)

    def _walk_top_level(
        self,
        node: Node,
        source: bytes,
        relative_file: str,
        unit: str,
        guards: tuple[str, ...] = (),
    ) -> None:
        for child in node.named_children:
            if child.type in {"preproc_ifdef", "preproc_if"}:
                condition_node = child.child_by_field_name("name") or child.child_by_field_name(
                    "condition"
                )
                condition_text = node_text(condition_node, source) or "cond"
                is_ifndef = bool(
                    child.children and node_text(child.children[0], source) == "#ifndef"
                )
                is_header_guard = (
                    is_ifndef
                    and relative_file.endswith(".h")
                    and not guards
                    and condition_text.rstrip("_").endswith("_H")
                )
                if is_header_guard:
                    next_guards = guards
                else:
                    label = f"!{condition_text}" if is_ifndef else condition_text
                    next_guards = (*guards, label)
                self._walk_top_level(child, source, relative_file, unit, next_guards)
            elif child.type == "preproc_else":
                else_guards = (
                    (*guards[:-1], guards[-1].lstrip("!"))
                    if guards and guards[-1].startswith("!")
                    else ((*guards[:-1], f"!{guards[-1]}") if guards else ("else",))
                )
                self._walk_top_level(child, source, relative_file, unit, else_guards)
            elif child.type == "preproc_elif":
                condition_node = child.child_by_field_name("condition")
                condition_text = node_text(condition_node, source) or "elif"
                elif_guards = (*guards[:-1], condition_text) if guards else (condition_text,)
                self._walk_top_level(child, source, relative_file, unit, elif_guards)
            elif child.type in _TOP_LEVEL_CONTAINERS:
                self._walk_top_level(child, source, relative_file, unit, guards)
            elif child.type == "preproc_include":
                self._record_include(child, source, relative_file)
            elif child.type == "type_definition":
                self._record_typedef(child, source)
            elif child.type == "preproc_function_def":
                self._record_macro(child, source, relative_file, unit, guards)
            elif child.type == "function_definition":
                self._record_function(child, source, relative_file, unit, guards)
            elif child.type == "declaration":
                self._record_declaration(child, source, relative_file, unit, guards)

    def _record_include(self, node: Node, source: bytes, relative_file: str) -> None:
        path_node = node.child_by_field_name("path")
        if path_node is None:
            return

        include_path = node_text(path_node, source).strip('<>"')
        if include_path:
            self.includes[relative_file].append(include_path)

    def _record_typedef(self, node: Node, source: bytes) -> None:
        type_node = node.child_by_field_name("type")
        declarator = node.child_by_field_name("declarator")

        if (
            type_node is None
            or type_node.type != "struct_specifier"
            or declarator is None
            or declarator.type != "type_identifier"
        ):
            return

        struct_name_node = type_node.child_by_field_name("name")
        if struct_name_node is not None:
            alias_name = node_text(declarator, source)
            self.typedefs[alias_name] = node_text(struct_name_node, source)

    def _record_macro(
        self,
        node: Node,
        source: bytes,
        relative_file: str,
        unit: str,
        guards: tuple[str, ...] = (),
    ) -> None:
        name_node = node.child_by_field_name("name")
        short_name = node_text(name_node, source)
        if not short_name:
            return

        line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        params_node = node.child_by_field_name("parameters")
        macro_params = (
            [
                {
                    "name": node_text(param, source),
                    "type": "macro_arg",
                    "kind": "positional",
                }
                for param in params_node.named_children
            ]
            if params_node is not None
            else []
        )

        qualified_name = self._allocate_qualified_name(unit, short_name, line)
        definition = CDefinition(
            name=qualified_name,
            short_name=short_name,
            kind="macro",
            file=relative_file,
            unit=unit,
            line=line,
            end_line=end_line,
            returns="macro",
            parameters=macro_params,
            guard=_format_guard_condition(guards),
            source_bytes=source,
        )
        self.definitions[qualified_name] = definition
        self.macros[short_name].append(qualified_name)

    def _record_function(
        self,
        node: Node,
        source: bytes,
        relative_file: str,
        unit: str,
        guards: tuple[str, ...] = (),
    ) -> None:
        if _has_corrupted_signature(node, source):
            return

        declarator = node.child_by_field_name("declarator")
        short_name, params_node = _extract_function_name_and_params(declarator, source)
        if not short_name:
            return

        line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        is_static = _has_storage_specifier(node, source, "static")
        is_inline = _has_storage_specifier(node, source, "inline")

        qualified_name = self._allocate_qualified_name(unit, short_name, line)
        definition = CDefinition(
            name=qualified_name,
            short_name=short_name,
            kind="function",
            file=relative_file,
            unit=unit,
            line=line,
            end_line=end_line,
            static=is_static,
            inline=is_inline,
            returns=_extract_return_type(node, source),
            parameters=_parse_parameters(params_node, source, self.typedefs),
            guard=_format_guard_condition(guards),
            body_node=node.child_by_field_name("body"),
            source_bytes=source,
        )
        self.definitions[qualified_name] = definition
        self.file_defs[relative_file][short_name].append(qualified_name)

        if relative_file.endswith(".h"):
            self.header_defs[short_name].append(qualified_name)
        elif not is_static:
            self.global_defs[short_name].append(qualified_name)

    def _record_declaration(
        self,
        node: Node,
        source: bytes,
        relative_file: str,
        unit: str,
        guards: tuple[str, ...] = (),
    ) -> None:
        type_node = node.child_by_field_name("type")
        struct_type = extract_struct_type(type_node, source, self.typedefs)

        for child in node.named_children:
            if child.type == "init_declarator":
                value_node = child.child_by_field_name("value")
                declarator_node = child.child_by_field_name("declarator")
                if value_node is not None and value_node.type == "initializer_list":
                    # Macro-wrapped tables like DEFINE_SCHED_CLASS(fair) = { ... }
                    # parse with a parenthesized_declarator and hide the struct type.
                    effective_type = (
                        None
                        if declarator_node is not None
                        and declarator_node.type == "parenthesized_declarator"
                        else struct_type
                    )
                    self._record_ops_initializer(
                        value_node, source, relative_file, effective_type
                    )
            elif child.type in {"function_declarator", "pointer_declarator"}:
                self._record_prototype(node, child, source, relative_file, unit, guards)

    def _record_prototype(
        self,
        declaration_node: Node,
        declarator: Node,
        source: bytes,
        relative_file: str,
        unit: str,
        guards: tuple[str, ...] = (),
    ) -> None:
        short_name, params_node = _extract_function_name_and_params(declarator, source)
        if not short_name:
            return

        line = declaration_node.start_point.row + 1
        end_line = declaration_node.end_point.row + 1

        prototype = CDefinition(
            name=f"{unit}.{short_name}",
            short_name=short_name,
            kind="declaration",
            file=relative_file,
            unit=unit,
            line=line,
            end_line=end_line,
            static=_has_storage_specifier(declaration_node, source, "static"),
            inline=_has_storage_specifier(declaration_node, source, "inline"),
            returns=_extract_return_type(declaration_node, source),
            parameters=_parse_parameters(params_node, source, self.typedefs),
            guard=_format_guard_condition(guards),
            source_bytes=source,
        )
        self._pending_prototypes.append(prototype)

    def finalize_prototypes(self) -> None:
        """Promote forward declarations that have no concrete function body in their unit."""
        for prototype in self._pending_prototypes:
            if self.file_defs.get(prototype.file, {}).get(prototype.short_name):
                continue

            qualified_name = self._allocate_qualified_name(
                prototype.unit, prototype.short_name, prototype.line
            )
            prototype.name = qualified_name
            self.definitions[qualified_name] = prototype
            self.declarations[prototype.short_name].append(qualified_name)

        self._pending_prototypes.clear()

    def _record_ops_initializer(
        self,
        initializer_list: Node,
        source: bytes,
        relative_file: str,
        struct_type: str | None,
    ) -> None:
        for entry in initializer_list.named_children:
            if entry.type != "initializer_pair":
                continue

            designator = entry.child_by_field_name("designator")
            value_node = entry.child_by_field_name("value")
            if (
                designator is None
                or value_node is None
                or designator.type != "field_designator"
            ):
                continue

            field_name = node_text(designator, source).lstrip(".")
            target_name = _extract_initializer_target(value_node, source)
            if field_name and target_name:
                self.ops_entries.append((relative_file, struct_type, field_name, target_name))

    def finalize_ops_tables(self) -> None:
        """Resolve designated-initializer function pointers to indexed definitions."""
        for relative_file, struct_type, field_name, target_name in self.ops_entries:
            matches = self.resolve_symbol_in_file(relative_file, target_name)
            if len(matches) != 1:
                continue

            target = matches[0]
            if self.definitions[target].kind != "function":
                continue

            struct_bucket = struct_type or "macro"
            if struct_type and target not in self.ops_by_type_field[(struct_type, field_name)]:
                self.ops_by_type_field[(struct_type, field_name)].append(target)

            if target not in self.ops_by_field[field_name][struct_bucket]:
                self.ops_by_field[field_name][struct_bucket].append(target)

        for targets in self.ops_by_type_field.values():
            targets.sort()

        for by_struct in self.ops_by_field.values():
            for targets in by_struct.values():
                targets.sort()

    def resolve_symbol_in_file(self, relative_file: str, symbol_name: str) -> list[str]:
        """Resolve a C identifier following translation-unit linkage rules."""
        local_matches = self.file_defs.get(relative_file, {}).get(symbol_name, [])
        if local_matches:
            return sorted(local_matches)

        global_matches = self.global_defs.get(symbol_name, [])
        if global_matches:
            return sorted(global_matches)

        header_matches = self.header_defs.get(symbol_name, [])
        if header_matches:
            file_includes = self.includes.get(relative_file, [])
            preferred = [
                symbol
                for symbol in header_matches
                if any(
                    self.definitions[symbol].file.endswith(include_path)
                    for include_path in file_includes
                )
            ]
            return sorted(preferred or header_matches)

        macro_matches = self.macros.get(symbol_name, [])
        if macro_matches:
            return sorted(macro_matches)

        declaration_matches = self.declarations.get(symbol_name, [])
        if declaration_matches:
            return sorted(declaration_matches)

        return []

    def _format_candidate(self, name: str) -> str:
        definition = self.definitions[name]
        if definition.guard:
            return f"{name} ({definition.source}, #ifdef {definition.guard})"
        return f"{name} ({definition.source})"

    def entrypoint(self, query: str) -> str:
        if query in self.definitions:
            return query

        # Prefer concrete function definitions over prototypes or macros on short-name lookup.
        function_matches = sorted(
            name
            for name, definition in self.definitions.items()
            if definition.kind == "function"
            and (definition.short_name == query or name.endswith(f".{query}"))
        )
        if len(function_matches) == 1:
            return function_matches[0]
        if len(function_matches) > 1:
            formatted = ", ".join(self._format_candidate(name) for name in function_matches)
            raise ValueError(f"Ambiguous entrypoint {query}: {formatted}")

        any_matches = sorted(
            name
            for name, definition in self.definitions.items()
            if definition.short_name == query or name.endswith(f".{query}")
        )
        if len(any_matches) == 1:
            return any_matches[0]
        if any_matches:
            formatted = ", ".join(self._format_candidate(name) for name in any_matches)
            raise ValueError(f"Ambiguous entrypoint {query}: {formatted}")

        raise ValueError(f"Unknown entrypoint {query}")


def _extract_initializer_target(value_node: Node, source: bytes) -> str | None:
    if value_node.type == "identifier":
        return node_text(value_node, source)

    if value_node.type == "pointer_expression" and value_node.named_children:
        operand = value_node.named_children[0]
        if operand.type == "identifier":
            return node_text(operand, source)

    return None


def build_c_index(root: Path, scope: Path) -> CSourceIndex:
    if not scope.is_relative_to(root) or not scope.exists():
        raise ValueError(f"Expected a C source path under {root}: {scope}")

    index = CSourceIndex()
    parser = Parser(_C_LANGUAGE)
    base_dir = scope.parent if scope.is_file() else scope

    if scope.is_file():
        if scope.suffix.lower() in {".c", ".h"} and not scope.is_symlink():
            index.add_file(scope, root, base_dir, parser)
    else:
        for directory, subdirs, filenames in os.walk(scope):
            subdirs[:] = sorted(
                name
                for name in subdirs
                if not name.startswith(".") and name not in _IGNORED_DIRS
            )
            for filename in sorted(filenames):
                file_path = Path(directory) / filename
                if file_path.suffix.lower() in {".c", ".h"} and not file_path.is_symlink():
                    index.add_file(file_path, root, base_dir, parser)

    index.finalize_prototypes()
    index.finalize_ops_tables()
    return index
