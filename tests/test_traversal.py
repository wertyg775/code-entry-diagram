import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.discovery import discover
from extraction.python.facts import PythonSource
from traversal.models import Mode, TraversalRequest
from traversal.planner import plan


class TraversalTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.package = self.root / "app"
        self.package.mkdir()
        self.write(
            "__init__",
            """
            from .api import entry as public, other, Box
            __all__ = ["public", "other", "Box"]
        """,
        )
        self.write(
            "api",
            """
            from math import sqrt
            from typing import Protocol
            class Box:
                value: int
            class Reader(Protocol):
                def read(self) -> int: ...
            def entry(reader: Reader, callback):
                return shared(), shared(), Box(), sqrt(4), callback(), reader.read(), len([])
            def other(): return shared()
            def shared(): return nested()
            def nested(): return shared()
            def _private(): return other()
        """,
        )

    def write(self, name, text):
        (self.package / f"{name}.py").write_text(dedent(text).strip() + "\n")

    def traverse(self, *names, mode=Mode.SUBSYSTEM, depth=None):
        request = TraversalRequest(mode, names, depth)
        source = PythonSource(self.root, Path("app"), None, planning=True)
        return plan(source, request, discover(source.index, names))

    def test_reexported_roots_share_expansions_and_report_cycles(self):
        result = self.traverse()
        self.assertEqual(
            result["expansions"],
            ["app.api.entry", "app.api.other", "app.api.shared", "app.api.nested"],
        )
        self.assertEqual(result["entrypoints"][0]["source"], "app/__init__.py:2")
        self.assertEqual(result["entrypoints"][0]["reason"], "__all__: public")
        bodies = result["bodies"]
        self.assertEqual(bodies["app.api.nested"]["calls"][0]["reason"], "cycle")
        self.assertEqual(bodies["app.api.other"]["calls"][0]["reason"], "shared definition")
        self.assertEqual(
            [s["action"] for s in bodies["app.api.entry"]["calls"]],
            ["expand", "reference", "leaf", "boundary", "dispatch", "boundary", "excluded"],
        )
        self.assertEqual(result["coverage"]["call_sites"], 10)
        self.assertEqual(
            result["coverage"]["by_action"],
            {
                "expand": 2,
                "reference": 3,
                "leaf": 1,
                "boundary": 2,
                "unresolved": 0,
                "dispatch": 1,
                "excluded": 1,
                "truncated": 0,
            },
        )

    def test_direct_scope_is_distinct_from_depth_truncation(self):
        direct = self.traverse("public", mode=Mode.FUNCTION)
        self.assertEqual(direct["expansions"], ["app.api.entry"])
        self.assertEqual(direct["coverage"]["by_action"]["truncated"], 0)
        self.assertIn("app.api.shared", direct["definitions"])
        limited = self.traverse("public", mode=Mode.ENTRYPOINT, depth=0)
        self.assertEqual(limited["coverage"]["by_action"]["truncated"], 2)
        self.assertEqual(limited["coverage"]["by_action"]["leaf"], 1)

    def test_explicit_roots_use_minimum_depth_and_deduplicate_aliases(self):
        result = self.traverse("public", "app.api.entry", "shared", depth=1)
        self.assertEqual(
            result["expansions"], ["app.api.entry", "app.api.shared", "app.api.nested"]
        )
        self.assertEqual(result["coverage"]["by_action"]["truncated"], 0)

    def test_public_fallback_and_shadowed_builtin(self):
        self.write("__init__", "")
        self.write(
            "api",
            """
            len = external_callable
            def run(): return len(1)
            def _private(): return run()
        """,
        )
        result = self.traverse()
        self.assertEqual(result["expansions"], ["app.api.run"])
        self.assertEqual(result["coverage"]["by_action"]["unresolved"], 1)

    def test_named_callbacks_are_conditional_and_honor_depth(self):
        self.write(
            "api",
            """
            def first(): return 1
            def second(): return 2
            def apply(callback): return callback()
            def entry(): return apply(first), apply(callback=second)
        """,
        )
        result = self.traverse("entry")
        self.assertEqual(result["expansions"], ["app.api.entry", "app.api.apply"])
        self.assertEqual(result["conditional_expansions"], ["app.api.first", "app.api.second"])
        call = result["bodies"]["app.api.apply"]["calls"][0]
        self.assertIsNone(call["target"])
        self.assertEqual(call["dispatch"]["candidates"], ["app.api.first", "app.api.second"])
        self.assertEqual(
            self.traverse("entry", depth=1)["coverage"]["unexpanded_dispatch_targets"], 2
        )

    def test_external_factory_return_type_on_instance_and_local(self):
        self.write(
            "api",
            """
            from unknown_dependency import Engine
            def create() -> Engine: return Engine()
            class App:
                def __init__(self): self.engine = create()
                def entry(self):
                    local = create()
                    return self.engine.run(), local.parse()
        """,
        )
        result = self.traverse("App.entry")
        sites = result["bodies"]["app.api.App.entry"]["calls"]
        for site in sites[1:]:
            self.assertEqual(site["action"], "boundary")
            self.assertEqual(site["evidence"], ["unknown_dependency.Engine"])

    def test_visitor_expands_possible_handlers_without_assuming_execution(self):
        self.write(
            "api",
            """
            import ast
            class Visitor(ast.NodeVisitor):
                def entry(self, node): return self.visit(node)
                def visit_Name(self, node): return helper()
            def helper(): return 1
        """,
        )
        result = self.traverse("Visitor.entry")
        self.assertEqual(result["expansions"], ["app.api.Visitor.entry"])
        self.assertEqual(
            result["conditional_expansions"], ["app.api.Visitor.visit_Name", "app.api.helper"]
        )
        self.assertEqual(result["coverage"]["by_action"]["dispatch"], 1)
        self.assertEqual(result["coverage"]["call_sites"], 2)

    def test_missing_and_conflicting_roots_or_limits(self):
        self.write("__init__", "__all__ = []")
        with self.assertRaisesRegex(ValueError, "No public"):
            self.traverse()
        for mode, names, depth in [
            (Mode.ENTRYPOINT, (), None),
            (Mode.FUNCTION, ("entry",), 2),
            (Mode.ENTRYPOINT, ("entry", "other"), None),
            (Mode.SUBSYSTEM, (), -1),
        ]:
            with self.subTest(mode=mode, names=names), self.assertRaises(ValueError):
                self.traverse(*names, mode=mode, depth=depth)
