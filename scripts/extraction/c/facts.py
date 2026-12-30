from pathlib import Path

from extraction.c.index import (
    CDefinition,
    build_c_index,
    extract_declarator_name,
    extract_struct_type,
    is_function_pointer_declarator,
    node_text,
)
from resolution.client import Client
from tree_sitter import Node

_BUILTINS = {
    "sizeof",
    "alignof",
    "_Alignof",
    "offsetof",
    "_Static_assert",
    "static_assert",
    "likely",
    "unlikely",
    "barrier",
    "READ_ONCE",
    "WRITE_ONCE",
    "container_of",
    "ARRAY_SIZE",
    "BUILD_BUG_ON",
    "WARN_ON",
    "WARN_ON_ONCE",
    "BUG_ON",
}

_LIBC_FUNCTIONS = {
    "printf",
    "fprintf",
    "snprintf",
    "sprintf",
    "puts",
    "malloc",
    "calloc",
    "realloc",
    "free",
    "memcpy",
    "memmove",
    "memset",
    "memcmp",
    "strlen",
    "strcmp",
    "strncmp",
    "strcpy",
    "strncpy",
    "strchr",
    "strstr",
    "assert",
    "abort",
    "exit",
    "qsort",
    "bsearch",
}


def _unwrap_callee_node(callee_node: Node) -> Node:
    """Strip parentheses and dereferences such as (*callback) to find the core callee."""
    current = callee_node

    while True:
        if current.type == "parenthesized_expression" and current.named_children:
            current = current.named_children[0]
            continue

        if (
            current.type == "pointer_expression"
            and current.children
            and current.children[0].type == "*"
            and current.named_children
        ):
            current = current.named_children[0]
            continue

        return current


def _collect_local_bindings(
    body_node: Node | None, source: bytes, typedefs: dict[str, str]
) -> tuple[dict[str, str], set[str]]:
    """Collect local struct variable types and local function-pointer variable names."""
    struct_vars: dict[str, str] = {}
    local_fn_pointers: set[str] = set()
    if body_node is None:
        return struct_vars, local_fn_pointers

    pending = [body_node]
    while pending:
        node = pending.pop()
        if node.type != "declaration":
            pending.extend(reversed(node.named_children))
            continue

        type_node = node.child_by_field_name("type")
        struct_type = extract_struct_type(type_node, source, typedefs)

        for child in node.named_children:
            declarator = (
                child.child_by_field_name("declarator")
                if child.type == "init_declarator"
                else child
            )
            if declarator is None:
                continue

            if is_function_pointer_declarator(declarator):
                if variable_name := extract_declarator_name(declarator, source):
                    local_fn_pointers.add(variable_name)
            elif struct_type and (variable_name := extract_declarator_name(declarator, source)):
                struct_vars[variable_name] = struct_type

    return struct_vars, local_fn_pointers


def _collect_call_nodes(body_node: Node | None) -> list[Node]:
    if body_node is None:
        return []

    calls: list[Node] = []
    pending = [body_node]
    while pending:
        node = pending.pop()
        if node.type == "call_expression":
            calls.append(node)
        pending.extend(reversed(node.named_children))

    return calls


class CSource:
    language = "c"

    def __init__(
        self,
        root: Path,
        scope: Path,
        client: Client | None = None,
        *,
        planning: bool = True,
    ):
        self.root = root.resolve()
        self.scope = (self.root / scope).resolve()
        self.client = client
        self.planning = planning
        self.index = build_c_index(self.root, self.scope)

    @property
    def diagnostics(self) -> list[str]:
        return self.index.diagnostics

    def discover(self, entrypoints: tuple[str, ...]) -> list[dict]:
        roots: dict[str, dict] = {}

        def register(name: str, reason: str, evidence: str) -> None:
            roots.setdefault(name, {"name": name, "reason": reason, "source": evidence})

        if entrypoints:
            for query in entrypoints:
                symbol = self.index.entrypoint(query)
                definition = self.index.definitions[symbol]
                register(symbol, f"explicit: {query}", definition.source)
            return list(roots.values())

        for symbol, definition in self.index.definitions.items():
            if (
                definition.kind == "function"
                and definition.short_name == "main"
                and not definition.static
            ):
                register(symbol, "C main entrypoint", definition.source)
        if roots:
            return list(roots.values())

        for symbol, definition in self.index.definitions.items():
            if (
                definition.kind == "function"
                and not definition.static
                and definition.file.endswith(".c")
            ):
                register(symbol, "non-static C function", definition.source)

        if not roots:
            for symbol, definition in self.index.definitions.items():
                if definition.kind == "function":
                    register(symbol, "in-scope C function", definition.source)

        if not roots:
            raise ValueError("No C function roots found. Specify --entrypoint explicitly.")

        return list(roots.values())

    def signature(self, name: str) -> dict:
        definition = self.index.definitions[name]
        result = {
            "kind": definition.kind,
            "source": definition.source,
            "parameters": definition.parameters,
            "returns": definition.returns,
            "lines": definition.lines,
        }
        if definition.static:
            result["static"] = True
        if definition.guard:
            result["guard"] = definition.guard
        return result

    def boundary(self, name: str) -> str | None:
        definition = self.index.definitions[name]
        if definition.kind == "declaration":
            return "declaration without implementation"
        if definition.kind == "macro":
            return "function-like macro"
        if definition.body_node is None:
            return "declaration without implementation"
        return None

    def classify_unresolved(self, site: dict) -> tuple[str, str]:
        resolution = site["resolution"]
        if resolution == "external":
            return "boundary", "external symbol"
        if resolution == "builtin":
            return "excluded", "compiler builtin"
        return "unresolved", resolution

    def is_leaf(self, name: str, definition: dict, reason: str) -> bool:
        return False

    def _resolve_ops_dispatch(
        self, receiver_name: str, field_name: str, struct_vars: dict[str, str]
    ) -> dict:
        struct_type = struct_vars.get(receiver_name)
        candidates: list[str] = []
        evidence = f"Indirect call through .{field_name}"

        if struct_type and (struct_type, field_name) in self.index.ops_by_type_field:
            matched = set(self.index.ops_by_type_field[(struct_type, field_name)])
            matched.update(self.index.ops_by_field.get(field_name, {}).get("macro", ()))
            candidates = sorted(matched)
            evidence = f"struct {struct_type}.{field_name}"
        elif field_name in self.index.ops_by_field:
            by_struct = self.index.ops_by_field[field_name]
            candidates = sorted(
                {target for targets in by_struct.values() for target in targets}
            )
            struct_names = ", ".join(sorted(by_struct))
            evidence = f"ops table .{field_name} ({struct_names})"

        return {"kind": "ops_table", "candidates": candidates, "evidence": evidence}

    def _extract_callback_bindings(
        self,
        caller: CDefinition,
        call_node: Node,
        target_name: str,
        fn_ptr_params: set[str],
    ) -> dict[str, str]:
        target_definition = self.index.definitions.get(target_name)
        if not target_definition or not target_definition.parameters:
            return {}

        arguments_node = call_node.child_by_field_name("arguments")
        if arguments_node is None:
            return {}

        bindings: dict[str, str] = {}
        for parameter, argument in zip(
            target_definition.parameters, arguments_node.named_children
        ):
            if not parameter.get("fn_ptr") or not parameter.get("name"):
                continue

            identifier_node = argument
            if argument.type == "pointer_expression" and argument.named_children:
                identifier_node = argument.named_children[0]
            if identifier_node.type != "identifier":
                continue

            symbol_name = node_text(identifier_node, caller.source_bytes)
            if symbol_name in fn_ptr_params:
                continue

            matches = self.index.resolve_symbol_in_file(caller.file, symbol_name)
            if len(matches) == 1 and self.index.definitions[matches[0]].kind == "function":
                bindings[parameter["name"]] = matches[0]

        return bindings

    def _collect_scope_bindings(
        self, definition: CDefinition
    ) -> tuple[dict[str, str], set[str], set[str]]:
        struct_vars, local_fn_pointers = _collect_local_bindings(
            definition.body_node, definition.source_bytes, self.index.typedefs
        )

        fn_ptr_params: set[str] = set()
        for parameter in definition.parameters or []:
            param_name = parameter.get("name")
            if not param_name:
                continue
            if parameter.get("fn_ptr"):
                fn_ptr_params.add(param_name)
            elif struct_type := parameter.get("struct_type"):
                struct_vars.setdefault(param_name, struct_type)

        return struct_vars, local_fn_pointers, fn_ptr_params

    def _resolve_identifier_call(
        self,
        site: dict,
        definition: CDefinition,
        symbol_name: str,
        fn_ptr_params: set[str],
        local_fn_pointers: set[str],
    ) -> None:
        if symbol_name in fn_ptr_params:
            site["resolution"] = "dynamic"
            site["dispatch"] = {
                "kind": "callback",
                "parameter": symbol_name,
                "candidates": [],
                "evidence": f"Invocation of function-pointer parameter {symbol_name}",
            }
            return

        if symbol_name in local_fn_pointers:
            site["resolution"] = "dynamic"
            site["dispatch"] = {
                "kind": "fn_pointer",
                "candidates": [],
                "evidence": f"Invocation of local function pointer {symbol_name}",
            }
            return

        if symbol_name in _BUILTINS or symbol_name.startswith("__builtin_"):
            site["resolution"] = "builtin"
            return

        matches = self.index.resolve_symbol_in_file(definition.file, symbol_name)
        if len(matches) == 1:
            site["target"] = matches[0]
            site["resolution"] = "direct"
        elif len(matches) > 1:
            if self._are_ifdef_variants(matches):
                guards = [self.index.definitions[name].guard or "unguarded" for name in matches]
                site["resolution"] = "dynamic"
                site["dispatch"] = {
                    "kind": "ifdef_variant",
                    "candidates": matches,
                    "evidence": f"Conditional compilation variants ({', '.join(guards)})",
                }
            else:
                site["candidates"] = matches
                site["resolution"] = "ambiguous"
        elif symbol_name in _LIBC_FUNCTIONS:
            site["resolution"] = "external"
            site["boundary_group"] = "libc"
        else:
            site["resolution"] = "outside scope or macro"

    def _are_ifdef_variants(self, candidates: list[str]) -> bool:
        """True when multiple definitions are compile-time #ifdef variants in one file."""
        files = {self.index.definitions[name].file for name in candidates}
        has_guard = any(self.index.definitions[name].guard for name in candidates)
        return len(files) == 1 and has_guard

    def _resolve_field_call(
        self,
        site: dict,
        field_expression: Node,
        source: bytes,
        struct_vars: dict[str, str],
    ) -> None:
        field_node = field_expression.child_by_field_name("field")
        receiver_node = field_expression.child_by_field_name("argument")
        field_name = node_text(field_node, source)
        receiver_name = node_text(receiver_node, source)

        site["resolution"] = "dynamic"
        if field_name:
            site["dispatch"] = self._resolve_ops_dispatch(
                receiver_name, field_name, struct_vars
            )

    def _analyze_call_site(
        self,
        definition: CDefinition,
        call_node: Node,
        struct_vars: dict[str, str],
        local_fn_pointers: set[str],
        fn_ptr_params: set[str],
    ) -> dict | None:
        source = definition.source_bytes
        callee_node = call_node.child_by_field_name("function")
        if callee_node is None:
            return None

        arguments_node = call_node.child_by_field_name("arguments")
        argument_texts = (
            [node_text(arg, source) for arg in arguments_node.named_children]
            if arguments_node is not None
            else []
        )

        site: dict = {
            "source": f"{definition.file}:{call_node.start_point.row + 1}",
            "callee": node_text(callee_node, source),
            "target": None,
            "resolution": "unresolved",
            "arguments": argument_texts,
        }

        target_node = _unwrap_callee_node(callee_node)
        if target_node.type == "identifier":
            self._resolve_identifier_call(
                site,
                definition,
                node_text(target_node, source),
                fn_ptr_params,
                local_fn_pointers,
            )
        elif target_node.type == "field_expression":
            self._resolve_field_call(site, target_node, source, struct_vars)
        else:
            site["resolution"] = "dynamic"

        if site["target"]:
            callbacks = self._extract_callback_bindings(
                definition, call_node, site["target"], fn_ptr_params
            )
            if callbacks:
                site["callback_bindings"] = callbacks

        return site

    def body(self, name: str) -> dict:
        definition = self.index.definitions[name]
        struct_vars, local_fn_pointers, fn_ptr_params = self._collect_scope_bindings(definition)

        sites: list[dict] = []
        for call_node in _collect_call_nodes(definition.body_node):
            site = self._analyze_call_site(
                definition, call_node, struct_vars, local_fn_pointers, fn_ptr_params
            )
            if site is not None:
                sites.append(site)

        return {"calls": sites}
