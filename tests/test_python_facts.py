import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.facts import extract


class PythonFactsTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.package = self.root / "app"
        self.package.mkdir()
        self.source("__init__", "from .models import Box")
        self.source(
            "models",
            """
            raise RuntimeError('must not import')

            class Box:
                value: int

                def __init__(self, value: int) -> None:
                    self.value = value

                def read(self) -> int:
                    return self.value
        """,
        )
        self.source(
            "main",
            """
            from . import Box as Wrapper
            from .helpers import load as fetch

            async def entry(value: int, /, *, enabled: bool = True) -> int | None:
                box: Wrapper = Wrapper(fetch(value))
                return box.value if enabled else None
        """,
        )
        self.source(
            "helpers",
            """
            def load(value: int) -> int:
                return load(value - 1) if value else 0
        """,
        )

    def source(self, name, text):
        (self.package / f"{name}.py").write_text(dedent(text).strip() + "\n")

    def facts(self, entry="entry", depth=2):
        return extract(self.root, Path("app"), entry, depth)

    def test_relative_import_alias_and_reexport(self):
        facts = self.facts()
        entry = facts["definitions"]["app.main.entry"]
        self.assertEqual(entry["source"], "app/main.py:4")
        self.assertEqual(entry["returns"], "int | None")
        self.assertEqual(entry["parameters"][0]["kind"], "positional_only")
        self.assertEqual(entry["parameters"][1]["default"], "True")
        self.assertEqual(entry["parameters"][1]["kind"], "keyword_only")
        self.assertTrue(entry["async"])
        body = facts["bodies"][facts["entrypoint"]]
        self.assertEqual(
            [call["target"] for call in body["calls"]], ["app.helpers.load", "app.models.Box"]
        )
        self.assertEqual(body["assignments"][0]["targets"], ["box"])
        self.assertEqual(body["returns"][0]["expression"], "box.value if enabled else None")
        self.assertEqual(body["accesses"][0]["expression"], "box.value")
        box = facts["definitions"]["app.models.Box"]
        self.assertEqual(box["fields"], {"value": "int"})
        self.assertEqual([p["name"] for p in box["parameters"]], ["value"])
        self.assertEqual(facts["bodies"]["app.models.Box"]["accesses"][0]["access"], "Store")

    def test_depth_boundary_and_recursion(self):
        facts = self.facts(depth=0)
        self.assertEqual(list(facts["bodies"]), ["app.main.entry"])
        self.assertIn("app.helpers.load", facts["definitions"])
        recursive = self.facts("load", 100)["bodies"]
        self.assertEqual(list(recursive), ["app.helpers.load"])
        self.assertEqual(
            recursive["app.helpers.load"]["calls"][0]["target"], "app.helpers.load"
        )
        with self.assertRaisesRegex(ValueError, "depth"):
            self.facts(depth=-1)

    def test_declared_receiver_and_dynamic_calls(self):
        self.source(
            "run",
            """
            from .models import Box
            def run(reader: Box, callback):
                def deferred():
                    return Box(1)
                return callback(reader.read())
        """,
        )
        facts = self.facts("run.run")
        method, callback = facts["bodies"][facts["entrypoint"]]["calls"]
        self.assertEqual(method["resolution"], "declared_receiver")
        self.assertEqual(method["target"], "app.models.Box.read")
        self.assertIsNone(callback["target"])
        self.assertEqual(callback["arguments"], ["reader.read()"])

    def test_ambiguous_name_and_syntax_diagnostics(self):
        self.source("other", "def entry(): return 1")
        self.source("broken", "def missing(")
        with self.assertRaisesRegex(ValueError, "Ambiguous entrypoint"):
            self.facts()
        self.assertIn("app/broken.py", self.facts("main.entry")["diagnostics"][0])
        with self.assertRaisesRegex(ValueError, "Unknown entrypoint"):
            self.facts("absent")

    def test_reexport_cycle_and_shadowed_imports_stay_unresolved(self):
        self.source("a", "from .b import call")
        self.source("b", "from .a import call")
        self.source(
            "shadow",
            """
            from .a import call
            from .helpers import load
            def start(callback):
                load = callback
                return call(load())
        """,
        )
        facts = self.facts("start")
        calls = facts["bodies"][facts["entrypoint"]]["calls"]
        self.assertEqual([call["target"] for call in calls], [None, None])
