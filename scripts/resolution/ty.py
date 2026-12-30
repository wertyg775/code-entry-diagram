import ast
import linecache
import tokenize
from pathlib import Path
from urllib.parse import unquote, urlsplit

from resolution.client import Client


class TyResolver:
    def __init__(self, client: Client, root: Path, definitions: dict, scope: Path):
        self.client = client
        self.root = root
        self.scope = scope
        self.opened = set()
        self.symbols = {}
        for definition in definitions.values():
            uri = (root / definition.file).as_uri()
            self.symbols[uri, definition.node.lineno - 1] = definition

    def document(self, file: str) -> str:
        path = self.root / file
        uri = path.as_uri()
        if uri not in self.opened:
            with tokenize.open(path) as stream:
                text = stream.read()
            self.client.send(
                method="textDocument/didOpen",
                params={
                    "textDocument": {
                        "uri": uri,
                        "languageId": "python",
                        "version": 1,
                        "text": text,
                    }
                },
            )
            self.opened.add(uri)
        return uri

    def position(self, file: str, node: ast.Name | ast.Attribute) -> dict:
        if isinstance(node, ast.Attribute):
            line = node.end_lineno
            column = node.end_col_offset - len(node.attr.encode())
        else:
            line = node.lineno
            column = node.col_offset
        return {
            "textDocument": {"uri": self.document(file)},
            "position": {"line": line - 1, "character": column},
        }

    def inferred_type(self, file: str, target: ast.Name) -> str | None:
        hover = self.client.request("textDocument/hover", self.position(file, target))
        if not hover:
            return None
        value = hover["contents"]["value"].split("\n---", 1)[0].strip()
        return value if value and value != "Unknown" else None

    def symbol_at(self, location: dict) -> str | None:
        start = location["range"]["start"]
        definition = self.symbols.get((location["uri"], start["line"]))
        if definition is None:
            return None
        line = linecache.getline(str(self.root / definition.file), start["line"] + 1)
        prefix = line.encode()[: start["character"]].split()
        if prefix not in ([b"def"], [b"async", b"def"], [b"class"]):
            return None
        return definition.name

    def locations(self, method: str, position: dict) -> list[dict]:
        locations = self.client.request(f"textDocument/{method}", position) or []
        return [locations] if isinstance(locations, dict) else locations

    @staticmethod
    def _collection_stub(path: Path, line: int) -> bool:
        if path.parent.name != "stdlib" or "typeshed" not in path.parts:
            return False
        if path.name == "builtins.pyi":
            return True
        if path.name not in {"typing.pyi", "_collections_abc.pyi"}:
            return False
        lines = linecache.getlines(str(path))
        for offset in range(min(line, len(lines)) - 1, -1, -1):
            text = lines[offset].strip()
            if text.startswith("class "):
                owner = text.split()[1].split("(")[0].split("[")[0].rstrip(":")
                return owner in {
                    "Mapping",
                    "MutableMapping",
                    "Sequence",
                    "MutableSequence",
                    "AbstractSet",
                    "MutableSet",
                    "Collection",
                    "Set",
                }
        return False

    def _outside(self, locations: list[dict], site: dict) -> None:
        definitions = set()
        for location in locations:
            uri = urlsplit(location["uri"])
            if uri.scheme != "file":
                return
            path = Path(unquote(uri.path))
            if path.is_relative_to(self.scope) and "site-packages" not in path.parts:
                return
            definitions.add((path, location["range"]["start"]["line"] + 1))

        builtin = all(self._collection_stub(path, line) for path, line in definitions)
        site["resolution"] = "builtin" if builtin else "external"
        site["evidence"] = sorted(f"{path.name}:{line}" for path, line in definitions)

    def resolve_call(self, file: str, node: ast.expr, site: dict) -> None:
        if not isinstance(node, (ast.Name, ast.Attribute)):
            return
        if site["resolution"] == "declared_receiver":
            locations = self.locations("implementation", self.position(file, node))
            matches = {self.symbol_at(location) for location in locations}
            alternatives = matches - {None, site["target"]}
            if alternatives:
                site["implementations"] = sorted(alternatives)
        elif site["target"] is None:
            locations = self.locations("definition", self.position(file, node))
            matches = {self.symbol_at(location) for location in locations}
            if None not in matches and len(matches) == 1:
                site.update(target=matches.pop(), resolution="lsp_definition")
            elif candidates := matches - {None}:
                site["candidates"] = sorted(candidates)
            elif locations:
                self._outside(locations, site)
