import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.facts import extract


class DispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, module: str, source: str) -> None:
        (self.root / f"{module}.py").write_text(dedent(source).strip() + "\n", encoding="utf-8")

    def calls(self, entry: str) -> list[dict]:
        facts = extract(self.root, Path("."), entry, 0)
        return facts["bodies"][facts["entrypoint"]]["calls"]

    def test_inherited_visitor_has_possible_hooks_not_a_fixed_target(self) -> None:
        self.write(
            "base",
            """
            from ast import NodeVisitor as Walker

            class Base(Walker):
                def visit_Name(self, node): pass
                def visit_Assign(self, node): pass
                def generic_visit(self, node): pass
            """,
        )
        self.write(
            "main",
            """
            from base import Base as Parent

            class Visitor(Parent):
                def visit_Name(self, node): pass
                def visit_statements(self, nodes):
                    for node in nodes:
                        self.visit(node)
            """,
        )
        (site,) = self.calls("Visitor.visit_statements")
        self.assertIsNone(site["target"])
        self.assertEqual(site["resolution"], "dynamic")
        dispatch = site["dispatch"]
        self.assertEqual(dispatch["kind"], "visitor")
        self.assertCountEqual(
            dispatch["candidates"],
            ["base.Base.visit_Assign", "base.Base.generic_visit", "main.Visitor.visit_Name"],
        )
        self.assertIn("ast.NodeVisitor", dispatch["evidence"])

    def test_transformer_and_overridden_visit(self) -> None:
        self.write(
            "main",
            """
            import ast as syntax

            class Rewrite(syntax.NodeTransformer):
                def visit_Call(self, node): return node
                def run(self, node): return self.visit(node)

            class Custom(Rewrite):
                def visit(self, node): return node

            class Child(Custom):
                def run(self, node): return self.visit(node)

            class NodeVisitor:
                def run(self, node): return self.visit(node)
            """,
        )
        (site,) = self.calls("Rewrite.run")
        self.assertEqual(site["dispatch"]["candidates"], ["main.Rewrite.visit_Call"])
        for entry in ["Child.run", "NodeVisitor.run"]:
            with self.subTest(entry=entry):
                (site,) = self.calls(entry)
                self.assertNotIn("dispatch", site)

    def test_callbacks_do_not_include_constructors_or_untyped_attributes(self) -> None:
        self.write(
            "main",
            """
            from collections.abc import Callable as Handler

            class Runner:
                done: Handler[[], None]

                def __init__(self, fire: Handler[[], None]):
                    self.tick: Handler[[], None]
                    self.fire = fire

                @classmethod
                def create(cls, fire): return cls(fire)

                def run(self, before, /, *, after: Handler[[], None]):
                    before()
                    self.tick()
                    self.fire()
                    self.done()
                    after()
                    self.unknown()
            """,
        )
        (constructor,) = self.calls("Runner.create")
        self.assertNotIn("dispatch", constructor)
        before, tick, fire, done, after, unknown = self.calls("Runner.run")
        self.assertNotIn("dispatch", unknown)
        for site in [before, tick, fire, done, after]:
            with self.subTest(callee=site["callee"]):
                self.assertEqual(site["resolution"], "dynamic")
                self.assertIsNone(site["target"])
                self.assertEqual(site["dispatch"]["kind"], "callback")
                self.assertEqual(site["dispatch"]["candidates"], [])
                self.assertTrue(site["dispatch"]["evidence"])
