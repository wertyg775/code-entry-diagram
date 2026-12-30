import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.dataflow import analyze
from extraction.python.discovery import discover
from extraction.python.facts import PythonSource
from traversal.models import Mode, TraversalRequest
from traversal.planner import plan


class DataFlowTests(unittest.TestCase):
    def body(self, text):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.py").write_text(dedent(text))
            nodes = {}
            source = PythonSource(root, Path("."), None, planning=True, call_nodes=nodes)
            request = TraversalRequest(Mode.FUNCTION, ("entry",))
            facts = plan(source, request, discover(source.index, request.entrypoints))
            analyze(source.index, facts, nodes)
            return facts["bodies"]["app.entry"]

    def test_alias_rebinding_field_paths_and_keyword_order(self):
        body = self.body("""
            class Item:
                name: str
            class Box:
                item: Item
            def read() -> Box: ...
            def save(name: str, origin: Box, flag: bool = False) -> int: ...
            def entry() -> int:
                box = read(); saved = box.item
                box = read()
                return save(origin=box, name=saved.name)
        """)
        first, second, save = body["calls"]
        origin, name = save["bindings"]
        self.assertEqual((origin["arg"], origin["value"]["from"]), (1, second["id"]))
        self.assertEqual(name["arg"], 0)
        self.assertEqual(
            name["value"], {"from": first["id"], "path": ["item", "name"], "type": "str"}
        )
        self.assertEqual(save["omitted"][0]["default"], "False")
        self.assertEqual(
            body["flow"]["returns"][0]["value"], {"from": save["id"], "type": "int"}
        )

    def test_branch_merge_and_early_return(self):
        body = self.body("""
            def a() -> int: ...
            def b() -> int: ...
            def entry(flag, skip, original: int):
                if skip:
                    return original
                if flag:
                    value = a()
                else:
                    value = b()
                return value
        """)
        early, result = body["flow"]["returns"]
        self.assertEqual(early["value"]["parameter"], "original")
        choice = body["flow"]["steps"][result["value"]["from"]]
        self.assertEqual(choice["op"], "alternative")
        self.assertEqual(
            [v["from"] for v in choice["inputs"]], [c["id"] for c in body["calls"]]
        )

    def test_dictionary_iteration_unpack_and_shadowing(self):
        body = self.body("""
            class Item:
                name: str
            def read(key: int) -> Item: ...
            def save(value: str) -> bool: ...
            def entry(keys: list[int], item: str):
                rows = {key: read(key) for key in keys}
                flags = [save(item.name) for key, item in rows.items()]
                return flags, item
        """)
        sites = {site["callee"]: site for site in body["calls"]}
        read, items, save = sites["read"], sites["rows.items"], sites["save"]
        self.assertEqual(read["bindings"][0]["value"]["type"], "int")
        self.assertEqual(save["bindings"][0]["value"]["type"], "str")
        steps = body["flow"]["steps"]
        collect = steps[items["receiver"]["from"]]
        self.assertEqual(collect["inputs"][1]["from"], read["id"])
        result = steps[body["flow"]["returns"][0]["value"]["from"]]
        self.assertEqual(result["inputs"][0]["type"], "list[bool]")
        self.assertEqual(result["inputs"][1]["parameter"], "item")

    def test_replace_keeps_original_producer_distinct(self):
        body = self.body("""
            from dataclasses import dataclass, replace
            @dataclass
            class Box:
                value: int
            def entry(item: int):
                box = Box(value=item)
                return replace(box, value=2)
        """)
        original, changed = body["calls"]
        self.assertEqual(changed["bindings"][0]["value"]["from"], original["id"])
        self.assertEqual(changed["bindings"][1]["expected"], "int")
        self.assertEqual(
            body["flow"]["returns"][0]["value"], {"from": changed["id"], "type": "Box"}
        )

    def test_collected_results_preserve_both_loop_paths(self):
        body = self.body("""
            def good() -> int: ...
            def bad() -> int: ...
            def entry(flags: list[bool]):
                results = []
                for flag in flags:
                    if flag:
                        results.append(good())
                        continue
                    results.append(bad())
                return tuple(results)
        """)
        steps = body["flow"]["steps"]
        convert = body["calls"][-1]
        self.assertEqual(convert["result_type"], "tuple[int, ...]")
        choice = steps[convert["bindings"][0]["value"]["from"]]
        alternatives = [steps[item["from"]] for item in choice["inputs"]]
        self.assertEqual([x["op"] for x in alternatives], ["list", "append", "append"])
        self.assertEqual(
            [x["inputs"][1]["from"] for x in alternatives[1:]],
            [body["calls"][i]["id"] for i in (0, 2)],
        )

    def test_unknown_callback_keeps_producer_without_inventing_positions(self):
        body = self.body("""
            def first() -> int: ...
            def entry(callback, enabled):
                if enabled:
                    return callback(first())
        """)
        first, call = body["calls"]
        (binding,) = call["bindings"]
        self.assertIsNone(binding["arg"])
        self.assertEqual(binding["value"]["from"], first["id"])
        self.assertTrue(body["flow"]["returns"][1]["implicit"])
