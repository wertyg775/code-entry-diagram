import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent

from adapters.protocol import Adapter, DataFlowAdapter
from adapters.registry import create_adapter
from rendering.callgraph import render_callgraph
from traversal.models import Mode, TraversalRequest
from traversal.planner import plan

TRACE_CLI = Path(__file__).resolve().parents[1] / "scripts" / "trace.py"


class CAdapterTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sched = self.root / "kernel" / "sched"
        self.sched.mkdir(parents=True)

        self.write(
            "sched.h",
            """
            struct rq;
            struct task_struct;
            struct sched_class {
                struct task_struct *(*pick_next_task)(struct rq *rq);
                void (*enqueue_task)(struct rq *rq, struct task_struct *p);
            };
            #define switch_to(prev, next) do { __switch_to(prev, next); } while (0)
            extern void switch_mm_irqs_off(struct rq *rq, struct task_struct *next);
            static inline void update_rq_clock(struct rq *rq) {
                __update_rq_clock(rq);
            }
            """,
        )
        self.write(
            "fair.c",
            """
            #include "sched.h"

            static void update_curr(struct rq *rq) {
                memcpy(rq, rq, sizeof(*rq));
            }

            static struct task_struct *pick_next_task_fair(struct rq *rq) {
                update_curr(rq);
                return 0;
            }

            DEFINE_SCHED_CLASS(fair) = {
                .pick_next_task = pick_next_task_fair,
            };
            """,
        )
        self.write(
            "rt.c",
            """
            #include "sched.h"

            static void update_curr(struct rq *rq) {
                WARN_ON_ONCE(!rq);
            }

            static struct task_struct *pick_next_task_rt(struct rq *rq) {
                update_curr(rq);
                return 0;
            }

            const struct sched_class rt_sched_class = {
                .pick_next_task = pick_next_task_rt,
            };
            """,
        )
        self.write(
            "core.c",
            """
            #include "sched.h"

            #ifdef CONFIG_SMP
            static void balance_rq(struct rq *rq) {
                rcu_note_context_switch(0);
            }
            #endif

            static struct task_struct *pick_next_task(struct rq *rq, const struct sched_class *class) {
                if (likely(class)) {
                    return class->pick_next_task(rq);
                }
                return 0;
            }

            static void context_switch(struct rq *rq, struct task_struct *prev, struct task_struct *next) {
                switch_mm_irqs_off(rq, next);
                switch_to(prev, next);
            }

            void __sched notrace __schedule(int sched_mode) {
                struct rq *rq = 0;
                struct task_struct *prev = 0;
                const struct sched_class *class = 0;
                update_rq_clock(rq);
                balance_rq(rq);
                struct task_struct *next = pick_next_task(rq, class);
                context_switch(rq, prev, next);
            }
            """,
        )

    def write(self, name: str, text: str) -> None:
        (self.sched / name).write_text(dedent(text).strip() + "\n", encoding="utf-8")

    def test_kernel_sched_slice_resolves_linkage_ops_tables_and_boundaries(self):
        adapter = create_adapter(self.root, Path("kernel/sched"))
        self.assertIsInstance(adapter, Adapter)
        self.assertNotIsInstance(adapter, DataFlowAdapter)
        self.assertEqual(adapter.language, "c")

        request = TraversalRequest(Mode.ENTRYPOINT, ("__schedule",), depth=3)
        result = plan(adapter, request, adapter.discover(request.entrypoints))
        result.update(language=adapter.language, diagnostics=adapter.diagnostics)

        # Direct spine inside core.c + inline header definition in sched.h
        self.assertEqual(
            result["expansions"],
            [
                "core.__schedule",
                "sched_h.update_rq_clock",
                "core.balance_rq",
                "core.pick_next_task",
                "core.context_switch",
            ],
        )
        # Ops-table dispatch finds BOTH DEFINE_SCHED_CLASS(fair) and const struct sched_class rt!
        # And static update_curr() in fair.c vs rt.c resolves cleanly to each file's own static helper!
        self.assertEqual(
            result["conditional_expansions"],
            [
                "fair.pick_next_task_fair",
                "rt.pick_next_task_rt",
                "fair.update_curr",
                "rt.update_curr",
            ],
        )

        # Verify context_switch hits declaration-only boundary & macro boundary
        cs_calls = {c["callee"]: c for c in result["bodies"]["core.context_switch"]["calls"]}
        self.assertEqual(cs_calls["switch_mm_irqs_off"]["action"], "boundary")
        self.assertEqual(
            cs_calls["switch_mm_irqs_off"]["reason"], "declaration without implementation"
        )
        self.assertEqual(cs_calls["switch_to"]["action"], "boundary")
        self.assertEqual(cs_calls["switch_to"]["reason"], "function-like macro")

        # Verify builtins are excluded, libc is boundary, unknown external is honestly unresolved
        fair_calls = {c["callee"]: c for c in result["bodies"]["fair.update_curr"]["calls"]}
        self.assertEqual(fair_calls["memcpy"]["action"], "boundary")
        self.assertEqual(fair_calls["memcpy"]["boundary_group"], "libc")
        self.assertNotIn("sizeof", fair_calls)

        pick_calls = {c["callee"]: c for c in result["bodies"]["core.pick_next_task"]["calls"]}
        self.assertEqual(pick_calls["likely"]["action"], "excluded")

        rt_calls = {c["callee"]: c for c in result["bodies"]["rt.update_curr"]["calls"]}
        self.assertEqual(rt_calls["WARN_ON_ONCE"]["action"], "excluded")

        bal_calls = {c["callee"]: c for c in result["bodies"]["core.balance_rq"]["calls"]}
        self.assertEqual(bal_calls["rcu_note_context_switch"]["action"], "unresolved")

        # Verify full deterministic Mermaid render
        rendered = render_callgraph(result)
        self.assertIn("# Entrypoint Map: `__schedule`", rendered)
        self.assertIn('subgraph g1["kernel/sched/core.c"]', rendered)
        self.assertIn('subgraph g3["kernel/sched/fair.c"]', rendered)
        self.assertIn('subgraph g4["kernel/sched/rt.c"]', rendered)
        self.assertIn("class->pick_next_task", rendered)
        self.assertIn("pick_next_task_fair()", rendered)
        self.assertIn("pick_next_task_rt()", rendered)
        self.assertIn("fair.update_curr()", rendered)
        self.assertIn("rt.update_curr()", rendered)

    def test_function_pointer_callback_propagation_works_in_c(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "cb"
            src.mkdir()
            (src / "callbacks.c").write_text(
                dedent(
                    """
                    static void on_hit(int v) {}
                    static void on_miss(int v) {}
                    static void invoke(void (*cb)(int), int v) {
                        (*cb)(v);
                    }
                    void run(int x) {
                        invoke(on_hit, x);
                        invoke(&on_miss, x);
                    }
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            adapter = create_adapter(root, Path("cb"))
            request = TraversalRequest(Mode.ENTRYPOINT, ("run",), depth=3)
            result = plan(adapter, request, adapter.discover(request.entrypoints))
            self.assertEqual(result["expansions"], ["callbacks.run", "callbacks.invoke"])
            self.assertEqual(
                result["conditional_expansions"], ["callbacks.on_hit", "callbacks.on_miss"]
            )
            call = result["bodies"]["callbacks.invoke"]["calls"][0]
            self.assertEqual(call["action"], "dispatch")
            self.assertEqual(
                call["dispatch"]["candidates"], ["callbacks.on_hit", "callbacks.on_miss"]
            )

    def test_explain_cli_autodetects_c_and_analyze_fails_cleanly(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(TRACE_CLI),
                "explain",
                "--root",
                str(self.root),
                "--scope",
                "kernel/sched",
                "--entrypoint",
                "__schedule",
                "--depth",
                "3",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("Language: `c`", proc.stdout)
        self.assertIn("pick_next_task_fair()", proc.stdout)
        self.assertIn("## Where to Read", proc.stdout)

        bad = subprocess.run(
            [
                sys.executable,
                "-B",
                str(TRACE_CLI),
                "analyze",
                "--root",
                str(self.root),
                "--scope",
                "kernel/sched",
                "--mode",
                "entrypoint",
                "--entrypoint",
                "__schedule",
            ],
            capture_output=True,
            check=False,
            text=True,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("not supported for 'c'", bad.stderr)
