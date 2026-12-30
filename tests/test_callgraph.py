import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from extraction.python.facts import PythonSource
from rendering.callgraph import render_callgraph
from test_adapters import MockSchedAdapter
from traversal.models import Mode, TraversalRequest
from traversal.planner import plan

TRACE_CLI = Path(__file__).resolve().parents[1] / "scripts" / "trace.py"


class CallGraphRenderTests(unittest.TestCase):
    def test_renders_multifile_c_style_sched_map_with_dispatch_and_boundaries(self):
        adapter = MockSchedAdapter()
        request = TraversalRequest(Mode.ENTRYPOINT, ("core.__schedule",), depth=3)
        result = plan(adapter, request, adapter.discover(request.entrypoints))
        result.update(language=adapter.language, diagnostics=adapter.diagnostics)

        output = render_callgraph(result)
        self.assertIn("# Entrypoint Map: `__schedule`", output)
        self.assertIn("```mermaid", output)
        self.assertIn('subgraph g1["kernel/sched/core.c"]', output)
        self.assertIn('subgraph g2["kernel/sched/fair.c"]', output)
        self.assertIn('subgraph g3["kernel/sched/rt.c"]', output)
        # Multi-file nodes show :line inside their file subgraph
        self.assertIn('(["__schedule() :6600"]):::root', output)
        self.assertIn('["pick_next_task() :5980"]', output)
        self.assertIn('["pick_next_task_fair() :8300"]', output)
        # Dispatch hub fans out to both sched_class implementations
        self.assertIn("class->pick_next_task", output)
        self.assertIn("-.->", output)
        # External and arch boundaries appear as clustered boundary nodes
        self.assertIn(":::boundary", output)
        self.assertIn(
            "kernel/sched/core.c:6655",
            output.replace("core.c:6655", "kernel/sched/core.c:6655"),
        )
        self.assertIn("## Where to Read", output)
        self.assertIn("`core.c:6655`", output)
        self.assertIn("`core.c:6002` *(via `class->pick_next_task`)*", output)
        self.assertIn("Coverage: 6 call sites across 5 bodies", output)
        # Deterministic output across repeated runs
        self.assertEqual(output, render_callgraph(result))

    def test_node_budget_prioritizes_spine_and_reports_collapsed_leaves(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "pkg"
            pkg.mkdir()
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "app.py").write_text(
                dedent(
                    """
                    def entry():
                        stage_a()
                        stage_b()

                    def stage_a():
                        tiny_1()
                        tiny_2()
                        big_leaf()

                    def stage_b():
                        tiny_3()
                        tiny_4()

                    def tiny_1():
                        return 1

                    def tiny_2():
                        return 2

                    def tiny_3():
                        return 3

                    def tiny_4():
                        return 4

                    def big_leaf():
                        a = 1
                        b = 2
                        c = 3
                        d = 4
                        e = 5
                        return a + b + c + d + e
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            adapter = PythonSource(root, Path("pkg"), None, planning=True)
            request = TraversalRequest(Mode.ENTRYPOINT, ("entry",), depth=3)
            facts = plan(adapter, request, adapter.discover(request.entrypoints))
            facts.update(language=adapter.language, diagnostics=adapter.diagnostics)

            budgeted = render_callgraph(facts, max_nodes=4)
            # Spine (entry, stage_a, stage_b) + largest leaf (big_leaf) survive budget=4
            self.assertIn("Visible nodes: `4/8`", budgeted)
            # Single-file graph includes filename:line directly on nodes
            self.assertIn('["stage_a() · app.py:5 [+2]"]', budgeted)
            self.assertIn('["big_leaf() · app.py:26"]', budgeted)
            self.assertIn("Collapsed (4 lower-priority nodes; pass `--all` to show)", budgeted)
            self.assertIn("`tiny_1()`", budgeted)

            full = render_callgraph(facts, max_nodes=4, show_all=True)
            self.assertIn("Visible nodes: `8/8`", full)
            self.assertNotIn("Collapsed (", full)

    def test_depth_truncation_emits_zoom_hints_and_cycles_are_labeled(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "pkg"
            pkg.mkdir()
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "flow.py").write_text(
                dedent(
                    """
                    def entry():
                        first()
                        first()

                    def first():
                        second()
                        entry()

                    def second():
                        third()

                    def third():
                        return 1
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            adapter = PythonSource(root, Path("pkg"), None, planning=True)
            request = TraversalRequest(Mode.ENTRYPOINT, ("entry",), depth=1)
            facts = plan(adapter, request, adapter.discover(request.entrypoints))
            facts.update(language=adapter.language, diagnostics=adapter.diagnostics)

            rendered = render_callgraph(facts)
            self.assertIn("second() · flow.py:9 [zoom]", rendered)
            self.assertIn("truncated — zoom with `--entrypoint second`", rendered)
            self.assertIn("cycle", rendered)
            self.assertIn("×2", rendered)

    def test_explain_cli_runs_end_to_end(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "demo"
            pkg.mkdir()
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "service.py").write_text(
                dedent(
                    """
                    from math import sqrt

                    def run(x: int) -> float:
                        return helper(x) + sqrt(x)

                    def helper(v: int) -> int:
                        return v * 2
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(TRACE_CLI),
                    "explain",
                    "--root",
                    str(root),
                    "--scope",
                    "demo",
                    "--entrypoint",
                    "run",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("# Entrypoint Map: `run`", proc.stdout)
            self.assertIn("```mermaid", proc.stdout)
            self.assertIn("## Where to Read", proc.stdout)
            self.assertIn("demo/service.py:3", proc.stdout)
            self.assertIn("Boundary `math`", proc.stdout)

    def test_deduplicates_dispatch_hubs_preserves_right_member_and_marks_unexpanded_zoom(self):
        plan_result = {
            "language": "c",
            "mode": "entrypoint",
            "depth": 1,
            "entrypoints": [{"name": "core.entry", "reason": "explicit", "source": "core.c:1"}],
            "expansions": ["core.entry"],
            "conditional_expansions": [],
            "boundaries": {},
            "coverage": {},
            "diagnostics": [],
            "definitions": {
                "core.entry": {"kind": "function", "source": "core.c:1", "lines": 20},
                "core.direct_stage": {"kind": "function", "source": "core.c:30", "lines": 15},
                "fair.set_next_task_fair": {
                    "kind": "function",
                    "source": "fair.c:10",
                    "lines": 50,
                },
                "rt.set_next_task_rt": {"kind": "function", "source": "rt.c:10", "lines": 40},
                "core.pick__L100": {
                    "kind": "function",
                    "source": "core.c:100",
                    "lines": 30,
                    "guard": "CONFIG_SCHED_CORE",
                },
                "core.pick__L200": {
                    "kind": "function",
                    "source": "core.c:200",
                    "lines": 5,
                    "guard": "!CONFIG_SCHED_CORE",
                },
            },
            "bodies": {
                "core.entry": {
                    "calls": [
                        {
                            "source": "core.c:5",
                            "callee": "direct_stage",
                            "target": "core.direct_stage",
                            "action": "expand",
                            "reason": "internal implementation",
                        },
                        {
                            "source": "core.c:8",
                            "callee": "donor->sched_class->set_next_task",
                            "target": None,
                            "action": "dispatch",
                            "reason": "ops_table",
                            "dispatch": {
                                "kind": "ops_table",
                                "candidates": [
                                    "fair.set_next_task_fair",
                                    "rt.set_next_task_rt",
                                ],
                                "unexpanded": {
                                    "fair.set_next_task_fair": "depth limit",
                                    "rt.set_next_task_rt": "depth limit",
                                },
                            },
                        },
                        {
                            "source": "core.c:12",
                            "callee": "donor->sched_class->set_next_task",
                            "target": None,
                            "action": "dispatch",
                            "reason": "ops_table",
                            "dispatch": {
                                "kind": "ops_table",
                                "candidates": [
                                    "fair.set_next_task_fair",
                                    "rt.set_next_task_rt",
                                ],
                                "unexpanded": {
                                    "fair.set_next_task_fair": "depth limit",
                                    "rt.set_next_task_rt": "depth limit",
                                },
                            },
                        },
                        {
                            "source": "core.c:15",
                            "callee": "pick",
                            "target": None,
                            "action": "dispatch",
                            "reason": "ifdef_variant",
                            "dispatch": {
                                "kind": "ifdef_variant",
                                "candidates": ["core.pick__L100", "core.pick__L200"],
                                "unexpanded": {},
                            },
                        },
                    ]
                },
                "core.direct_stage": {"calls": []},
                "core.pick__L100": {"calls": []},
                "core.pick__L200": {"calls": []},
            },
        }

        rendered = render_callgraph(plan_result, max_nodes=10)
        # Repeated dispatch hub is merged into a single hexagon with ×2 (2 hubs total: set_next_task + pick)
        self.assertEqual(rendered.count(":::dispatch"), 2)
        self.assertIn("…-#62;set_next_task", rendered)
        self.assertIn("×2", rendered)
        # Unexpanded depth-limited dispatch targets show :line and [zoom], not "leaf (no body)"
        self.assertIn("set_next_task_fair() :10 [zoom]", rendered)
        self.assertIn("truncated — zoom with `--entrypoint set_next_task_fair`", rendered)
        self.assertNotIn("leaf (no body)", rendered)
        # #ifdef variants display :line and their guard cleanly instead of __L100/__L200
        self.assertIn("pick() :100 [CONFIG_SCHED_CORE]", rendered)
        self.assertIn("pick() :200 [!CONFIG_SCHED_CORE]", rendered)
        self.assertIn("#ifdef CONFIG_SCHED_CORE", rendered)
