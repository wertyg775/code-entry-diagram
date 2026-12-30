import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.discovery import discover
from extraction.python.facts import PythonSource, extract
from resolution.client import session
from traversal.models import Mode, TraversalRequest
from traversal.planner import plan


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="typed trace ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.write(
            "models",
            """
            class Reader:
                def read(self) -> str:
                    return 'base'

            class NetworkReader:
                def read(self) -> str:
                    return 'network'

            class FileReader(Reader):
                def read(self) -> str:
                    return 'file'

            def create() -> FileReader:
                return FileReader()
        """,
        )

    def write(self, module, source):
        (self.root / f"{module}.py").write_text(dedent(source).strip() + "\n", encoding="utf-8")

    def resolve(self, scope="."):
        with session(self.root, "ty", "server") as client:
            return extract(self.root, Path(scope), "entry", 1, client=client)

    def test_local_receiver_is_resolved_and_traversed(self):
        self.write(
            "main",
            """
            from models import create

            def entry() -> str:
                lecteur = create()
                résultat = 'α' + lecteur.read()
                return résultat
        """,
        )
        baseline = extract(self.root, Path("."), "entry", 1)
        self.assertIsNone(baseline["bodies"]["main.entry"]["calls"][1]["target"])
        facts = self.resolve()
        body = facts["bodies"]["main.entry"]
        self.assertEqual(body["assignments"][0]["inferred_types"], {"lecteur": "FileReader"})
        self.assertEqual(body["assignments"][1]["inferred_types"], {"résultat": "str"})
        self.assertEqual(body["calls"][1]["resolution"], "lsp_definition")
        self.assertEqual(body["calls"][1]["target"], "models.FileReader.read")
        self.assertIn("models.FileReader.read", facts["bodies"])

    def test_parameter_is_not_a_recursive_function(self):
        self.write(
            "main",
            """
            from collections.abc import Callable

            def entry(callback: Callable[[], str]) -> str:
                return callback()
        """,
        )
        call = self.resolve()["bodies"]["main.entry"]["calls"][0]
        self.assertIsNone(call["target"])
        self.assertEqual(call["resolution"], "dynamic")
        self.assertEqual(call["dispatch"]["kind"], "callback")

    def test_builtin_and_project_methods_with_identical_names(self):
        self.write(
            "main",
            """
            import re
            from collections.abc import Mapping

            class Repository:
                def get(self, name: str):
                    return name

            def entry(repository: Repository, mapping: Mapping[str, int], text: str):
                rows = []
                rows.append(text)
                return repository.get(text), mapping.get(text), text.strip(), re.compile(text).match(text)
            """,
        )
        facts = self.resolve()
        sites = {s["callee"]: s for s in facts["bodies"]["main.entry"]["calls"]}
        self.assertEqual(sites["repository.get"]["target"], "main.Repository.get")
        for expr in ("mapping.get", "rows.append", "text.strip"):
            self.assertEqual(sites[expr]["resolution"], "builtin")
            self.assertTrue(sites[expr]["evidence"])
        self.assertEqual(sites["re.compile(text).match"]["resolution"], "external")

    def test_union_keeps_alternatives_separate(self):
        self.write(
            "main",
            """
            from models import FileReader, NetworkReader

            def entry(reader: NetworkReader | FileReader) -> str:
                return reader.read()
        """,
        )
        call = self.resolve()["bodies"]["main.entry"]["calls"][0]
        self.assertIsNone(call["target"])
        self.assertEqual(
            call["candidates"], ["models.FileReader.read", "models.NetworkReader.read"]
        )

        with session(self.root, "ty", "server") as client:
            adapter = PythonSource(self.root, Path("."), client, planning=True)
            request = TraversalRequest(Mode.ENTRYPOINT, ("entry",))
            result = plan(adapter, request, discover(adapter.index, request.entrypoints))
        self.assertEqual(result["expansions"], ["main.entry"])
        self.assertEqual(
            result["bodies"]["main.entry"]["calls"][0]["reason"], "ambiguous target"
        )
        self.assertEqual(result["coverage"]["by_action"]["unresolved"], 1)

    def test_declared_receiver_is_not_replaced_by_implementation(self):
        self.write(
            "main",
            """
            from models import Reader

            def entry(reader: Reader) -> str:
                return reader.read()
        """,
        )
        call = self.resolve()["bodies"]["main.entry"]["calls"][0]
        self.assertEqual(call["target"], "models.Reader.read")
        self.assertEqual(call["resolution"], "declared_receiver")
        self.assertIn("models.FileReader.read", call["implementations"])

    def test_scope_is_not_widened_by_server(self):
        (self.root / "app").mkdir()
        self.write(
            "app/main",
            """
            from models import create

            def entry() -> str:
                return create().read()
        """,
        )
        facts = self.resolve("app")
        self.assertEqual(list(facts["definitions"]), ["main.entry"])
        self.assertEqual(
            [site["target"] for site in facts["bodies"]["main.entry"]["calls"]], [None, None]
        )
