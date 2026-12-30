import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ir.validation import validate
from jsonschema import ValidationError
from rendering.mermaid import render


class TraceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "source").write_text("entry\nread\n")
        self.edge = {"from": "read1", "arg": 0, "path": ["item"]}
        self.consumer = {"id": "use1", "fn": "use", "inputs": [self.edge]}
        self.trace = {
            "version": 1,
            "entrypoint": "entry",
            "functions": {
                "entry": {"args": [], "returns": "Result", "source": "source:1"},
                "read": {"args": [], "returns": "Box", "source": "source:2"},
                "use": {"args": ["Item"], "returns": "Result", "source": "external"},
            },
            "fields": {"Box": {"item": "Item"}},
            "sections": [
                {
                    "kind": "entrypoint",
                    "title": "Read",
                    "calls": [{"id": "read1", "fn": "read"}],
                },
                {"kind": "handoff", "title": "Use", "calls": [self.consumer]},
            ],
        }

    def output(self):
        return render(self.trace, validate(self.trace, self.root))

    def test_split_result_links_each_consumer(self):
        self.trace["sections"].append(
            {
                "kind": "handoff",
                "title": "Use again",
                "calls": [{**self.consumer, "id": "use2"}],
            }
        )
        result = self.output()
        self.assertEqual(result.count("```mermaid"), 1)
        self.assertEqual(result.count('["Box"]'), 1)
        self.assertIn('r1 -->|"1: .item"| c2', result)
        self.assertIn('r1 -->|"1: .item"| c3', result)
        self.assertIn("use() [use1]", result)
        self.assertIn("use() [use2]", result)
        self.assertEqual(result, self.output())

    def test_dense_join_preserves_direct_input_alongside_indirect_paths(self):
        self.trace["functions"]["combine"] = {
            "args": ["Result", "Result", "Item"],
            "returns": "Summary",
            "source": "external",
        }
        self.trace["sections"][1]["calls"].extend(
            [
                {**self.consumer, "id": "use2"},
                {
                    "id": "join",
                    "fn": "combine",
                    "inputs": [
                        {"from": "use1", "arg": 0},
                        {"from": "use2", "arg": 1},
                        {**self.edge, "arg": 2},
                    ],
                },
            ]
        )
        result = self.output()
        self.assertNotIn('r1 -->|"3: .item"| c4', result)
        self.assertIn('c2 -->|"1: Result"| c4', result)
        self.assertIn('c3 -->|"2: Result"| c4', result)
        self.assertIn("`combine()` — 3 ← `read() → Box.item: Item`", result)

    def test_join_uses_receiving_argument_order_not_call_order(self):
        self.trace["functions"]["use"]["args"] = ["Item", "Box"]
        self.trace["sections"][0]["calls"].append({"id": "read2", "fn": "read"})
        self.consumer["inputs"].insert(0, {"from": "read2", "arg": 1})
        graph = self.output()
        self.assertIn('r1 -->|"1: .item"| c3', graph)
        self.assertIn('c2 -->|"2: Box"| c3', graph)
        self.assertNotIn("c1 --> c2", graph)
        self.assertIn('r3["Result"]', graph)

    def test_expansion_links_to_originating_graph_not_section_index(self):
        self.trace["sections"].append(
            {
                "kind": "expansion",
                "title": "Nested call",
                "parent": "use1",
                "calls": [{**self.consumer, "id": "other"}],
            }
        )
        result = self.output()
        self.assertEqual(result.count("```mermaid"), 2)
        self.assertIn("Expansion of 1: use()", result)
        self.assertIn("From 1: read()", result)
        self.assertIn("Box → 2", result)
        self.assertIn('x1 -->|"1: .item"| c3', result)

    def test_expansion_and_branch_do_not_pass_parent_result(self):
        section = self.trace["sections"][1]
        section.update(kind="expansion", parent="read1")
        self.consumer.pop("inputs")
        self.assertIn("Expansion of 1: read()", self.output())
        section["kind"] = "branch"
        with self.assertRaises(ValidationError):
            self.output()
        section["when"] = "cache hit"
        result = self.output()
        self.assertIn("Branch from 1: read() when cache hit", result)
        self.assertNotIn("From 1:", result)
        section["parent"] = "use1"
        with self.assertRaisesRegex(ValueError, "parent"):
            self.output()

    def test_type_change_requires_explanation(self):
        self.trace["fields"]["Box"]["item"] = "Item | None"
        with self.assertRaisesRegex(ValueError, "explain"):
            self.output()
        self.edge["via"] = "Skip None"
        result = self.output()
        self.assertIn("Item | None", result)
        self.assertIn("Skip None", result)
        self.assertIn("Item | None → Item", result)

    def test_long_field_does_not_split_short_union(self):
        field = "checked_expression_from_language_check"
        self.trace["fields"]["Box"] = {field: "Item | None"}
        self.edge.update(path=[field], via="Skip None")
        result = self.output()
        self.assertIn(f".{field}: Item | None", result)
        self.assertIn('r1 -->|"arg 1"| c2', result)

    def test_union_type_is_not_parsed_as_an_edge_delimiter(self):
        self.trace["functions"]["read"]["returns"] = "Item | None"
        self.edge.pop("path")
        self.edge["via"] = "Skip None"
        result = self.output()
        self.assertNotIn("Item | None", result.split("```mermaid")[1].split("```")[0])
        self.assertIn("Item | None → Item", result)

    def test_bad_links_are_rejected(self):
        for change in [{"from": "use1"}, {"arg": 1}, {"path": ["unknown"]}]:
            self.consumer["inputs"] = [{**self.edge, **change}]
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.output()

        self.consumer["inputs"] = []
        with self.assertRaisesRegex(ValueError, "handoff"):
            self.output()

    def test_local_references_must_resolve(self):
        for source in ["source:3", "missing:1", "../source:1"]:
            self.trace["functions"]["entry"]["source"] = source
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.output()

    def test_invalid_calls_fail_before_rendering(self):
        for change in [{"id": "read1"}, {"fn": "missing"}]:
            self.trace["sections"][1]["calls"] = [{**self.consumer, **change}]
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.output()

        self.trace["functions"]["use"]["args"] = ["Item\n    A->>B: fake"]
        with self.assertRaises(ValidationError):
            self.output()
