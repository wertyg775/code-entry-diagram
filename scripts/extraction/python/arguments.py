import ast

from extraction.python.index import SourceIndex, annotation, dotted


def _options(call: ast.expr) -> dict[str, ast.expr] | None:
    if not isinstance(call, ast.Call):
        return {}
    result = {}
    for item in call.keywords:
        if item.arg is None:
            return None
        result[item.arg] = item.value
    return result


def _flag(options: dict[str, ast.expr], name: str, default: bool) -> bool | None:
    if name not in options:
        return default
    value = options[name]
    if isinstance(value, ast.Constant) and isinstance(value.value, bool):
        return value.value
    return None


def parameters_for(
    index: SourceIndex, target: str | None, signature: dict | None
) -> list[dict] | None:
    if signature is not None and signature.get("parameters") is not None:
        return signature["parameters"]
    definition = index.definitions.get(target) if target else None
    if not definition or not isinstance(definition.node, ast.ClassDef):
        return None
    node = definition.node
    if (
        node.bases
        or node.keywords
        or len(node.decorator_list) != 1
        or f"{target}.__init__" in index.definitions
    ):
        return None

    def symbol(expr: ast.expr) -> str | None:
        name = dotted(expr)
        if not name:
            return None
        base, _, suffix = name.partition(".")
        local = f"{definition.module}.{base}"
        resolved = index.aliases.get(local, local)
        return f"{resolved}.{suffix}" if suffix else resolved

    decorator = node.decorator_list[0]
    func = decorator.func if isinstance(decorator, ast.Call) else decorator
    if symbol(func) != "dataclasses.dataclass":
        return None
    options = _options(decorator)
    if options is None:
        return None
    kw_only = _flag(options, "kw_only", False)
    if not _flag(options, "init", True) or kw_only is None:
        return None
    positional = []
    keywords = []
    for item in node.body:
        if (
            not isinstance(item, ast.AnnAssign)
            or not item.simple
            or not isinstance(item.target, ast.Name)
        ):
            continue
        hint = item.annotation
        if isinstance(hint, ast.Constant) and isinstance(hint.value, str):
            try:
                hint = ast.parse(hint.value, mode="eval").body
            except SyntaxError:
                return None
        kind = symbol(hint.value if isinstance(hint, ast.Subscript) else hint)
        if kind in ("typing.ClassVar", "typing_extensions.ClassVar"):
            continue
        if kind == "dataclasses.KW_ONLY":
            kw_only = True
            continue
        default = item.value
        only = kw_only
        if isinstance(default, ast.Call) and symbol(default.func) == "dataclasses.field":
            options = _options(default)
            if options is None:
                return None
            init = _flag(options, "init", True)
            if init is None:
                return None
            if not init:
                continue
            only = _flag(options, "kw_only", kw_only)
            if only is None:
                return None
            default = options.get("default")
            if factory := options.get("default_factory"):
                default = ast.Call(func=factory, args=[], keywords=[])
        parameter = {
            "name": item.target.id,
            "type": annotation(item.annotation),
            "kind": "keyword_only" if only else "positional",
        }
        if default is not None:
            parameter["default"] = ast.unparse(default)
        (keywords if only else positional).append(parameter)
    positional.extend(keywords)
    return positional


def bind_arguments(
    node: ast.Call, parameters: list[dict] | None
) -> tuple[list[dict], list[dict]]:
    formals = parameters if parameters is not None else ()
    positional = 0
    named = {}
    varargs = kwargs = None
    for i, parameter in enumerate(formals):
        kind = parameter["kind"]
        if kind in ("positional", "positional_only"):
            positional += 1
        if kind in ("positional", "keyword_only"):
            named[parameter["name"]] = i
        elif kind == "varargs":
            varargs = i
        elif kind == "kwargs":
            kwargs = i

    def entry(i: int | None) -> dict:
        if i is None:
            return {"arg": None, "parameter": None, "expected": "unresolved"}
        parameter = formals[i]
        return {"arg": i, "parameter": parameter["name"], "expected": parameter["type"]}

    actuals = []
    supplied = set()
    seen_keywords = set()
    star = double_star = False
    for offset, value in enumerate(node.args):
        star |= isinstance(value, ast.Starred)
        i = offset if offset < positional else varargs
        actual = entry(None if star else i)
        if parameters is None:
            actual["issue"] = "unknown signature"
        elif star:
            actual["issue"] = "unresolved positional unpacking"
        elif i is None:
            actual["issue"] = "unexpected positional argument"
        else:
            supplied.add(i)
        actuals.append(actual)
    for keyword in node.keywords:
        name = keyword.arg
        i = named.get(name, kwargs) if name is not None else None
        actual = entry(i)
        if name is not None:
            actual["keyword"] = name
        if parameters is None:
            actual["issue"] = "unknown signature"
        elif name is None:
            double_star = True
            actual["issue"] = "unresolved keyword unpacking"
        elif i is None:
            actual["issue"] = "unexpected keyword argument"
        elif name in seen_keywords or (i != kwargs and i in supplied):
            actual["issue"] = "duplicate argument"
        else:
            seen_keywords.add(name)
            supplied.add(i)
        actuals.append(actual)

    omitted = []
    for i, parameter in enumerate(formals):
        kind = parameter["kind"]
        if i in supplied or kind in ("varargs", "kwargs"):
            continue
        missing = entry(i)
        if (star and kind != "keyword_only") or (double_star and kind != "positional_only"):
            missing["issue"] = "possibly supplied by unpacking"
        elif "default" in parameter:
            missing["default"] = parameter["default"]
        else:
            missing["issue"] = "missing required argument"
        omitted.append(missing)
    return actuals, omitted
