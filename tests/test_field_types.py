import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.field_types import FieldTypes
from extraction.python.index import build_index


class FieldTypeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            modules = {
                "models": """
                    from dataclasses import dataclass
                    from collections.abc import Sequence as Rows
                    @dataclass
                    class Row:
                        count: int
                    @dataclass
                    class Batch:
                        rows: Rows['Row']
                        @property
                        def first(self) -> Row | None: ...
                """,
                "records": """
                    import models as m
                    class Result(m.Batch): pass
                    class Override(Result):
                        rows: list[str]
                        def first(self): ...
                """,
                "main": """
                    from records import Result as Output, Override
                    from typing import Optional as Maybe, Union, Tuple
                    import collections.abc as abc
                    import typing as t
                    class Row:
                        count: bytes
                    class list: pass
                """,
            }
            for name, source in modules.items():
                (root / f"{name}.py").write_text(dedent(source), encoding="utf-8")
            cls.types = FieldTypes(build_index(root, root))

    def test_projection_keeps_declaring_module_across_imports(self):
        rows = self.types.field("main", "'Maybe[Output]'", "rows")
        self.assertEqual(rows, ("models", "Rows['Row']"))
        row = self.types.element(*rows, iterate=True)
        self.assertEqual(self.types.field(*row, "count"), ("models", "int"))

    def test_nullable_property_and_overrides(self):
        first = self.types.field("main", "Union['Output', None]", "first")
        self.assertEqual(first, ("models", "Row | None"))
        self.assertEqual(self.types.field(*first, "count"), ("models", "int"))
        self.assertEqual(self.types.field("main", "Override", "rows"), ("records", "list[str]"))
        self.assertEqual(self.types.field("main", "Override", "first"), ("main", "unresolved"))

    def test_unknown_or_ambiguous_receivers(self):
        for receiver in ("Result", "other.Result", "Output | Override", "'broken['", "make()"):
            with self.subTest(receiver=receiver):
                self.assertEqual(
                    self.types.field("main", receiver, "rows"), ("main", "unresolved")
                )

    def test_mapping_keys_and_nested_values(self):
        mapping = "abc.Mapping[str, t.Sequence[Output]] | None"
        self.assertEqual(self.types.element("main", mapping, iterate=True), ("main", "str"))
        values = self.types.element("main", mapping)
        self.assertEqual(self.types.element(*values, index=2), ("main", "Output"))

    def test_fixed_and_homogeneous_tuples(self):
        pair = "Tuple[str, Output]"
        self.assertEqual(self.types.element("main", pair, index=0), ("main", "str"))
        self.assertEqual(self.types.element("main", pair, index=-1), ("main", "Output"))
        self.assertEqual(self.types.element("main", pair, index=2), ("main", "unresolved"))
        self.assertEqual(self.types.element("main", pair, iterate=True), ("main", "unresolved"))
        self.assertEqual(self.types.element("main", "tuple[int, int]"), ("main", "int"))
        self.assertEqual(
            self.types.element("main", "tuple[int, ...]", index=8), ("main", "int")
        )

    def test_iteration_does_not_imply_indexing(self):
        self.assertEqual(
            self.types.element("main", "t.Iterable[Row]", iterate=True), ("main", "Row")
        )
        for container in (
            "t.Iterable[Row]",
            "set[Row]",
            "list[Row]",
            "other.Sequence[Row]",
            "dict[str]",
        ):
            with self.subTest(container=container):
                self.assertEqual(self.types.element("main", container), ("main", "unresolved"))
