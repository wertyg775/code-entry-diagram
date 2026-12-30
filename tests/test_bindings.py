import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.facts import extract


class BindingTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, module: str, source: str) -> None:
        (self.root / f"{module}.py").write_text(dedent(source), encoding="utf-8")

    def calls(self, entry: str) -> list[dict]:
        facts = extract(self.root, Path("."), entry, 1)
        return facts["bodies"][facts["entrypoint"]]["calls"]

    def test_bound_method_through_imported_fields(self):
        self.write(
            "mapper",
            """
            class Mapper:
                def source_range_of(self, node): return node
        """,
        )
        self.write(
            "parser",
            """
            import mapper as m
            class Parsed:
                source_range_mapper: 'm.Mapper'
        """,
        )
        self.write(
            "main",
            """
            from parser import Parsed as Tree
            def entry(parsed: Tree, nodes):
                source_range_of = parsed.source_range_mapper.source_range_of
                return [source_range_of(node) for node in nodes]
        """,
        )
        (call,) = self.calls("main.entry")
        self.assertEqual(call["target"], "mapper.Mapper.source_range_of")
        self.assertEqual(call["resolution"], "callable_alias")

    def test_callable_aliases_and_inherited_methods(self):
        self.write(
            "base",
            """
            class Root:
                def read(self): return 0
            class Left(Root): pass
            class Right(Root):
                def read(self): return 1
        """,
        )
        self.write(
            "main",
            """
            from base import Left, Right
            def helper(): return 2
            class Reader(Left, Right):
                def entry(self, other: 'Reader'):
                    load = self.read
                    get = helper
                    return self.read(), other.read(), load(), get()
            class Child(Reader):
                def read(self): return super().read()
                def run(self):
                    load = self.read
                    return load()
        """,
        )
        self.assertEqual(
            [call["target"] for call in self.calls("main.Reader.entry")],
            ["base.Right.read", "base.Right.read", "base.Right.read", "main.helper"],
        )
        self.assertEqual(self.calls("main.Child.run")[0]["target"], "main.Child.read")
        self.assertEqual(self.calls("main.Child.read")[-1]["target"], "base.Right.read")

    def test_classmethod_constructor_requires_an_unmodified_class_receiver(self):
        self.write(
            "main",
            """
            class Record:
                @classmethod
                def create(kind): return kind()
                @classmethod
                def replace(cls, factory):
                    cls = factory
                    return cls()
                @staticmethod
                def other(cls): return cls()
                def ordinary(cls): return cls()
        """,
        )
        (call,) = self.calls("main.Record.create")
        self.assertEqual(call["target"], "main.Record")
        self.assertEqual(call["resolution"], "classmethod_constructor")
        for name in ("replace", "other", "ordinary"):
            with self.subTest(name=name):
                self.assertIsNone(self.calls(f"main.Record.{name}")[0]["target"])

    def test_branching_rebinding_and_shadowing_do_not_prove_an_alias(self):
        self.write(
            "main",
            """
            def helper(): return 1
            def callback(): return 2
            class Parent:
                def read(self): return 3
            class Child(Parent): pass
            def entry(callback, flag, reader: Child):
                first = helper
                if flag:
                    first = callback
                    second = helper
                third = callback
                reader = callback
                fourth = reader.read
                fifth = helper
                del fifth
                sixth = helper
                return first(), second(), third(), fourth(), fifth(), [sixth() for sixth in ()]
        """,
        )
        self.assertEqual([call["target"] for call in self.calls("main.entry")], [None] * 6)
