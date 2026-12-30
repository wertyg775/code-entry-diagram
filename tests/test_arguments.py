import ast
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.arguments import bind_arguments, parameters_for
from extraction.python.facts import signature
from extraction.python.index import build_index


class ArgumentTests(unittest.TestCase):
    def setUp(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "api.py").write_text(
                dedent("""
                import dataclasses as dc
                from dataclasses import dataclass, field as option
                from typing import ClassVar as Shared

                @dataclass(kw_only=True)
                class Record:
                    version: Shared[int] = 1
                    label: str = option(default='draft')
                    key: int = option(kw_only=False)
                    cached: bool = option(init=False)
                    tags: list[str] = option(default_factory=list)
                    @property
                    def summary(self) -> str: return self.label

                @dc.dataclass
                class Request:
                    path: str
                    _: dc.KW_ONLY
                    page: int = 1

                @dataclass(init=False)
                class Disabled:
                    key: int

                class Client:
                    label: str
                    def send(self, key: int, /, *rows: Record, flush: bool, **meta: str): pass

                def fetch(path: str, /, limit: int = 5, *, raw: bool = False): pass
            """),
                encoding="utf-8",
            )
            self.index = build_index(root, root)

    def parameters(self, name):
        target = f"api.{name}"
        return parameters_for(
            self.index, target, signature(self.index, self.index.definitions[target])
        )

    def bind(self, name, call):
        return bind_arguments(ast.parse(call, mode="eval").body, self.parameters(name))

    def test_generated_constructor_orders_only_init_fields(self):
        actuals, omitted = self.bind("Record", "Record(42)")
        self.assertEqual(actuals, [{"arg": 0, "parameter": "key", "expected": "int"}])
        self.assertEqual(
            omitted,
            [
                {"arg": 1, "parameter": "label", "expected": "str", "default": "'draft'"},
                {"arg": 2, "parameter": "tags", "expected": "list[str]", "default": "list()"},
            ],
        )
        actuals, omitted = self.bind("Request", "Request('/home', 2)")
        self.assertIn("issue", actuals[1])
        self.assertEqual(
            omitted, [{"arg": 1, "parameter": "page", "expected": "int", "default": "1"}]
        )

    def test_unproven_constructors_leave_actuals_unresolved(self):
        self.assertIsNone(self.parameters("Disabled"))
        actuals, omitted = self.bind("Client", "Client(0, label='abc')")
        self.assertEqual(omitted, [])
        self.assertEqual([item["arg"] for item in actuals], [None, None])
        self.assertEqual(actuals[1]["keyword"], "label")
        for item in actuals:
            self.assertEqual(item["expected"], "unresolved")
            self.assertIn("issue", item)

    def test_receiver_and_variadics_with_positional_only_name_in_kwargs(self):
        actuals, omitted = self.bind(
            "Client.send", "c.send(4, a, b, key='x', flush=True, tag='y')"
        )
        self.assertEqual(omitted, [])
        self.assertEqual([item["arg"] for item in actuals], [0, 1, 1, 3, 2, 3])
        self.assertEqual(
            [item["expected"] for item in actuals],
            ["int", "Record", "Record", "str", "bool", "str"],
        )
        self.assertFalse(any("issue" in item for item in actuals))

    def test_duplicate_and_invalid_keywords_do_not_hide_missing_parameters(self):
        actuals, omitted = self.bind("fetch", "fetch(path=p, limit=1, limit=2)")
        self.assertIn("issue", actuals[0])
        self.assertIn("issue", actuals[2])
        self.assertEqual(omitted[0]["parameter"], "path")
        self.assertIn("issue", omitted[0])
        self.assertEqual(omitted[1]["default"], "False")
        actuals, _ = self.bind("fetch", "fetch(p, 2, limit=3)")
        self.assertIn("issue", actuals[2])

    def test_unpacking_does_not_imply_defaults_or_fixed_positions(self):
        actuals, omitted = self.bind("fetch", "fetch(p, *rest, extra)")
        self.assertEqual([item["arg"] for item in actuals], [0, None, None])
        self.assertIn("issue", omitted[0])
        self.assertNotIn("default", omitted[0])
        self.assertEqual(omitted[1]["default"], "False")
        actuals, omitted = self.bind("fetch", "fetch(raw=True, **options)")
        self.assertEqual([item["arg"] for item in actuals], [2, None])
        self.assertIn("issue", actuals[1])
        self.assertEqual([item["parameter"] for item in omitted], ["path", "limit"])
        self.assertNotEqual(omitted[0]["issue"], omitted[1]["issue"])
        self.assertNotIn("default", omitted[1])
