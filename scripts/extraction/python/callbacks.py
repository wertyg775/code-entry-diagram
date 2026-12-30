import ast

from extraction.python.index import Definition, SourceIndex, dotted


def callback_bindings(
    index: SourceIndex, caller: Definition, node: ast.Call, target: str, shadowed: set[str]
) -> dict[str, str]:
    callee = index.definitions[target]
    if isinstance(callee.node, ast.ClassDef):
        callee = index.definitions.get(f"{target}.__init__")
        if not callee:
            return {}
    args = callee.node.args
    positional = [a.arg for a in (*args.posonlyargs, *args.args) if a.arg != callee.receiver]
    bindings = {}
    for name, value in zip(positional, node.args):
        if isinstance(value, ast.Starred):
            break
        bindings[name] = value
    bindings.update((item.arg, item.value) for item in node.keywords if item.arg)
    result = {}
    for name, value in bindings.items():
        symbol = dotted(value)
        if not symbol:
            continue
        base, _, member = symbol.partition(".")
        if member and base == caller.receiver:
            candidate = f"{caller.owner}.{member}"
        elif base not in shadowed:
            candidate = index.resolve(caller.module, symbol)
        else:
            continue
        if candidate in index.definitions:
            result[name] = candidate
    return result
