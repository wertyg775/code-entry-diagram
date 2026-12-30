import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from adapters.protocol import Adapter, AdapterSpec, DataFlowAdapter
from adapters.registry import _REGISTRY, create_adapter, detect_language, get_spec, register
from resolution.client import Client, LspError
from traversal.models import Mode, TraversalRequest
from traversal.planner import plan


class MockSchedAdapter:
    """Minimal non-Python Tier 1 adapter (C-style kernel/sched slice)."""

    language = "mock_c"

    def __init__(self) -> None:
        self._diagnostics: list[str] = []
        self._defs = {
            "core.__schedule": {
                "kind": "function",
                "source": "kernel/sched/core.c:6600",
                "parameters": [{"name": "sched_mode", "type": "int"}],
                "returns": "void",
                "lines": 90,
            },
            "core.pick_next_task": {
                "kind": "function",
                "source": "kernel/sched/core.c:5980",
                "parameters": [{"name": "rq", "type": "struct rq *"}],
                "returns": "struct task_struct *",
                "lines": 40,
            },
            "fair.pick_next_task_fair": {
                "kind": "function",
                "source": "kernel/sched/fair.c:8300",
                "parameters": [{"name": "rq", "type": "struct rq *"}],
                "returns": "struct task_struct *",
                "lines": 75,
            },
            "rt.pick_next_task_rt": {
                "kind": "function",
                "source": "kernel/sched/rt.c:1800",
                "parameters": [{"name": "rq", "type": "struct rq *"}],
                "returns": "struct task_struct *",
                "lines": 35,
            },
            "core.context_switch": {
                "kind": "function",
                "source": "kernel/sched/core.c:5310",
                "parameters": [],
                "returns": "struct rq *",
                "lines": 50,
            },
            "core.switch_to": {
                "kind": "macro",
                "source": "arch/x86/include/asm/switch_to.h:40",
                "parameters": None,
                "returns": "void",
            },
        }
        self._bodies = {
            "core.__schedule": {
                "calls": [
                    {
                        "source": "kernel/sched/core.c:6620",
                        "callee": "rq_lock",
                        "target": None,
                        "resolution": "header_external",
                        "evidence": ["kernel/sched/sched.h"],
                    },
                    {
                        "source": "kernel/sched/core.c:6640",
                        "callee": "likely",
                        "target": None,
                        "resolution": "compiler_builtin",
                    },
                    {
                        "source": "kernel/sched/core.c:6655",
                        "callee": "pick_next_task",
                        "target": "core.pick_next_task",
                        "resolution": "direct",
                    },
                    {
                        "source": "kernel/sched/core.c:6670",
                        "callee": "context_switch",
                        "target": "core.context_switch",
                        "resolution": "direct",
                    },
                ]
            },
            "core.pick_next_task": {
                "calls": [
                    {
                        "source": "kernel/sched/core.c:6002",
                        "callee": "class->pick_next_task",
                        "target": None,
                        "resolution": "ops_table",
                        "dispatch": {
                            "kind": "ops_table",
                            "candidates": [
                                "fair.pick_next_task_fair",
                                "rt.pick_next_task_rt",
                            ],
                            "evidence": "struct sched_class.pick_next_task",
                        },
                    }
                ]
            },
            "core.context_switch": {
                "calls": [
                    {
                        "source": "kernel/sched/core.c:5340",
                        "callee": "switch_to",
                        "target": "core.switch_to",
                        "resolution": "direct",
                    }
                ]
            },
            "fair.pick_next_task_fair": {"calls": []},
            "rt.pick_next_task_rt": {"calls": []},
        }

    @property
    def diagnostics(self) -> list[str]:
        return self._diagnostics

    def discover(self, entrypoints: tuple[str, ...]) -> list[dict]:
        return [
            {
                "name": name,
                "reason": f"explicit: {name}",
                "source": self._defs[name]["source"],
            }
            for name in entrypoints
        ]

    def signature(self, name: str) -> dict:
        return self._defs[name]

    def body(self, name: str) -> dict:
        return self._bodies[name]

    def boundary(self, name: str) -> str | None:
        if name == "core.switch_to":
            return "arch boundary"
        return None

    def classify_unresolved(self, site: dict) -> tuple[str, str]:
        resolution = site["resolution"]
        if resolution == "header_external":
            return "boundary", "external subsystem"
        if resolution == "compiler_builtin":
            return "excluded", "compiler builtin"
        return "unresolved", resolution

    def is_leaf(self, name: str, definition: dict, reason: str) -> bool:
        return False


class _StubClient(Client):
    def __init__(self, negotiated: str | None):
        self.negotiated = negotiated
        self.sent: list[dict] = []
        self.position_encoding = "utf-16"
        self.capabilities = {}

    def request(self, method: str, params: dict | None = None):
        self.sent.append({"method": method, "params": params})
        capabilities = {}
        if self.negotiated is not None:
            capabilities["positionEncoding"] = self.negotiated
        return {"capabilities": capabilities}

    def send(self, **message) -> None:
        self.sent.append(message)


class AdapterCoreTests(unittest.TestCase):
    def test_python_adapter_conforms_to_protocols(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
            adapter = create_adapter(root, Path("."), planning=True, collect_dataflow=True)
            self.assertIsInstance(adapter, Adapter)
            self.assertIsInstance(adapter, DataFlowAdapter)
            self.assertEqual(adapter.language, "python")
            sig = adapter.signature("app.run")
            self.assertEqual(sig["lines"], 2)

    def test_non_python_adapter_plans_without_python_assumptions(self):
        adapter = MockSchedAdapter()
        self.assertIsInstance(adapter, Adapter)
        self.assertNotIsInstance(adapter, DataFlowAdapter)
        request = TraversalRequest(Mode.ENTRYPOINT, ("core.__schedule",), depth=3)
        roots = adapter.discover(request.entrypoints)
        result = plan(adapter, request, roots)
        self.assertEqual(
            result["expansions"],
            ["core.__schedule", "core.pick_next_task", "core.context_switch"],
        )
        self.assertEqual(
            result["conditional_expansions"],
            ["fair.pick_next_task_fair", "rt.pick_next_task_rt"],
        )
        sched_calls = result["bodies"]["core.__schedule"]["calls"]
        self.assertEqual(
            [(c["action"], c["reason"]) for c in sched_calls],
            [
                ("boundary", "external subsystem"),
                ("excluded", "compiler builtin"),
                ("expand", "internal implementation"),
                ("expand", "internal implementation"),
            ],
        )
        self.assertEqual(result["coverage"]["by_action"]["dispatch"], 1)
        self.assertEqual(result["coverage"]["by_action"]["boundary"], 2)
        self.assertEqual(result["coverage"]["by_action"]["excluded"], 1)

    def test_language_detection_handles_single_empty_and_ambiguous_scopes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty = root / "empty"
            empty.mkdir()
            with self.assertRaisesRegex(ValueError, "No supported source files"):
                detect_language(root, Path("empty"))

            py_dir = root / "py_pkg"
            py_dir.mkdir()
            (py_dir / "mod.py").write_text("def f(): pass\n", encoding="utf-8")
            self.assertEqual(detect_language(root, Path("py_pkg")), "python")

            # Verify tie detection across registered languages (built-in python vs c)
            mixed = root / "mixed"
            mixed.mkdir()
            (mixed / "a.py").write_text("x = 1\n", encoding="utf-8")
            (mixed / "b.c").write_text("void f(void) {}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Ambiguous language"):
                detect_language(root, Path("mixed"))
            (mixed / "c.c").write_text("void g(void) {}\n", encoding="utf-8")
            self.assertEqual(detect_language(root, Path("mixed")), "c")

            # Verify custom language registration works cleanly
            spec = AdapterSpec(
                name="_test_mock_rs",
                extensions=(".rs",),
                factory=lambda *a, **kw: MockSchedAdapter(),
            )
            register(spec)
            try:
                rs_dir = root / "rs_crate"
                rs_dir.mkdir()
                (rs_dir / "lib.rs").write_text("fn main() {}\n", encoding="utf-8")
                self.assertEqual(detect_language(root, Path("rs_crate")), "_test_mock_rs")
            finally:
                _REGISTRY.pop("_test_mock_rs", None)

    def test_get_spec_rejects_unknown_language(self):
        with self.assertRaisesRegex(ValueError, "Unsupported language"):
            get_spec("cobol")

    def test_lsp_client_negotiates_encoding_flexibly(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            client_utf16 = _StubClient(None)
            client_utf16.initialize(root)
            self.assertEqual(client_utf16.position_encoding, "utf-16")

            client_utf8 = _StubClient("utf-8")
            client_utf8.initialize(root, require_encoding="utf-8")
            self.assertEqual(client_utf8.position_encoding, "utf-8")

            client_mismatch = _StubClient("utf-16")
            with self.assertRaises(LspError):
                client_mismatch.initialize(root, require_encoding="utf-8")
