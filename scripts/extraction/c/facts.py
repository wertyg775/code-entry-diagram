from pathlib import Path

from extraction.c.index import (
    CDefinition,
    _extract_struct_type,
    _is_fn_ptr_declarator,
    _param_name,
    _text,
    build_c_index,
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


def _unwrap_callee(node: Node) -> Node:
    current = node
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


def _collect_local_types(
    body_node: Node | None, source: bytes, typedefs: dict[str, str]
) -> tuple[dict[str, str], set[str]]:
    """Collect simple local struct variable types and local function pointers."""
    struct_vars: dict[str, str] = {}
    fn_ptr_vars: set[str] = set()
    if body_node is None:
        return struct_vars, fn_ptr_vars

    stack = [body_node]
    while stack:
        node = stack.pop()
        if node.type == "declaration":
            type_node = node.child_by_field_name("type")
            struct_type = _extract_struct_type(type_node, source, typedefs)
            for child in node.named_children:
                declarator = (
                    child.child_by_field_name("declarator")
                    if child.type == "init_declarator"
                    else child
                )
                if declarator is None:
                    continue
                if _is_fn_ptr_declarator(declarator):
                    if var := _param_name(declarator, source):
                        fn_ptr_vars.add(var)
                elif struct_type and (var := _param_name(declarator, source)):
                    struct_vars[var] = struct_type
        else:
            stack.extend(reversed(node.named_children))
    return struct_vars, fn_ptr_vars


def _collect_calls(body_node: Node | None) -> list[Node]:
    calls: list[Node] = []
    if body_node is None:
        return calls
    stack = [body_node]
    while stack:
        node = stack.pop()
        if node.type == "call_expression":
            calls.append(node)
        stack.extend(reversed(node.named_children))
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
                name = self.index.entrypoint(query)
                defn = self.index.definitions[name]
                register(name, f"explicit: {query}", defn.source)
            return list(roots.values())

        # Prefer main if present in scope; otherwise expose non-static .c definitions.
        for name, defn in self.index.definitions.items():
            if defn.kind == "function" and defn.short_name == "main" and not defn.static:
                register(name, "C main entrypoint", defn.source)
        if roots:
            return list(roots.values())

        for name, defn in self.index.definitions.items():
            if defn.kind == "function" and not defn.static and defn.file.endswith(".c"):
                register(name, "non-static C function", defn.source)

        if not roots:
            for name, defn in self.index.definitions.items():
                if defn.kind == "function":
                    register(name, "in-scope C function", defn.source)

        if not roots:
            raise ValueError("No C function roots found. Specify --entrypoint explicitly.")
        return list(roots.values())

    def signature(self, name: str) -> dict:
        defn = self.index.definitions[name]
        result = {
            "kind": defn.kind,
            "source": defn.source,
            "parameters": defn.parameters,
            "returns": defn.returns,
            "lines": defn.lines,
        }
        if defn.static:
            result["static"] = True
        return result

    def boundary(self, name: str) -> str | None:
        defn = self.index.definitions[name]
        if defn.kind == "declaration":
            return "declaration without implementation"
        if defn.kind == "macro":
            return "function-like macro"
        if defn.body_node is None:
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
        self, receiver_text: str, field_name: str, struct_vars: dict[str, str]
    ) -> dict:
        struct_type = struct_vars.get(receiver_text)
        candidates: list[str] = []
        evidence = f"Indirect call through .{field_name}"

        if struct_type and (struct_type, field_name) in self.index.ops_by_type_field:
            merged = set(self.index.ops_by_type_field[(struct_type, field_name)])
            merged.update(self.index.ops_by_field.get(field_name, {}).get("macro", ()))
            candidates = sorted(merged)
            evidence = f"struct {struct_type}.{field_name}"
        elif field_name in self.index.ops_by_field:
            by_struct = self.index.ops_by_field[field_name]
            merged = sorted({target for targets in by_struct.values() for target in targets})
            candidates = merged
            types = ", ".join(sorted(by_struct))
            evidence = f"ops table .{field_name} ({types})"

        return {"kind": "ops_table", "candidates": candidates, "evidence": evidence}

    def _callback_bindings(
        self,
        defn: CDefinition,
        call_node: Node,
        target_name: str,
        fn_ptr_params: set[str],
    ) -> dict[str, str]:
        target_def = self.index.definitions.get(target_name)
        if not target_def or not target_def.parameters:
            return {}
        args_node = call_node.child_by_field_name("arguments")
        if args_node is None:
            return {}
        arg_nodes = list(args_node.named_children)
        bindings: dict[str, str] = {}
        for param, arg in zip(target_def.parameters, arg_nodes):
            if not param.get("fn_ptr") or not param.get("name"):
                continue
            ident_node = arg
            if arg.type == "pointer_expression" and arg.named_children:
                ident_node = arg.named_children[0]
            if ident_node.type != "identifier":
                continue
            ident = _text(ident_node, defn.source_bytes)
            if ident in fn_ptr_params:
                continue
            resolved = self.index.resolve_symbol_in_file(defn.file, ident)
            if len(resolved) == 1 and self.index.definitions[resolved[0]].kind == "function":
                bindings[param["name"]] = resolved[0]
        return bindings

    def body(self, name: str) -> dict:
        defn = self.index.definitions[name]
        source = defn.source_bytes
        struct_vars, local_fn_ptrs = _collect_local_types(
            defn.body_node, source, self.index.typedefs
        )
        fn_ptr_params: set[str] = set()
        for param in defn.parameters or []:
            pname = param.get("name")
            if not pname:
                continue
            if param.get("fn_ptr"):
                fn_ptr_params.add(pname)
            elif struct_type := param.get("struct_type"):
                struct_vars.setdefault(pname, struct_type)

        sites: list[dict] = []
        for call_node in _collect_calls(defn.body_node):
            func_node = call_node.child_by_field_name("function")
            if func_node is None:
                continue
            callee_expr = _text(func_node, source)
            unwrapped = _unwrap_callee(func_node)
            call_line = call_node.start_point.row + 1
            args_node = call_node.child_by_field_name("arguments")
            arg_texts = (
                [_text(arg, source) for arg in args_node.named_children]
                if args_node is not None
                else []
            )
            site: dict = {
                "source": f"{defn.file}:{call_line}",
                "callee": callee_expr,
                "target": None,
                "resolution": "unresolved",
                "arguments": arg_texts,
            }

            if unwrapped.type == "identifier":
                ident = _text(unwrapped, source)
                if ident in fn_ptr_params:
                    site["resolution"] = "dynamic"
                    site["dispatch"] = {
                        "kind": "callback",
                        "parameter": ident,
                        "candidates": [],
                        "evidence": f"Invocation of function-pointer parameter {ident}",
                    }
                elif ident in local_fn_ptrs:
                    site["resolution"] = "dynamic"
                    site["dispatch"] = {
                        "kind": "fn_pointer",
                        "candidates": [],
                        "evidence": f"Invocation of local function pointer {ident}",
                    }
                elif ident in _BUILTINS or ident.startswith("__builtin_"):
                    site["resolution"] = "builtin"
                else:
                    matches = self.index.resolve_symbol_in_file(defn.file, ident)
                    if len(matches) == 1:
                        site["target"] = matches[0]
                        site["resolution"] = "direct"
                    elif len(matches) > 1:
                        site["candidates"] = matches
                        site["resolution"] = "ambiguous"
                    elif ident in _LIBC_FUNCTIONS:
                        site["resolution"] = "external"
                        site["boundary_group"] = "libc"
                    else:
                        site["resolution"] = "outside scope or macro"

            elif unwrapped.type == "field_expression":
                field_node = unwrapped.child_by_field_name("field")
                arg_node = unwrapped.child_by_field_name("argument")
                field_name = _text(field_node, source)
                receiver_text = _text(arg_node, source)
                if field_name:
                    site["resolution"] = "dynamic"
                    site["dispatch"] = self._resolve_ops_dispatch(
                        receiver_text, field_name, struct_vars
                    )
                else:
                    site["resolution"] = "dynamic"
            else:
                site["resolution"] = "dynamic"

            if site["target"]:
                callbacks = self._callback_bindings(
                    defn, call_node, site["target"], fn_ptr_params
                )
                if callbacks:
                    site["callback_bindings"] = callbacks
            sites.append(site)

        return {"calls": sites}
