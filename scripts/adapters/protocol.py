from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from graph.models import Source
from resolution.client import Client


@runtime_checkable
class Adapter(Source, Protocol):
    """Language-agnostic Tier 1 adapter contract for call-graph extraction."""

    language: str

    @property
    def diagnostics(self) -> list[str]: ...

    def discover(self, entrypoints: tuple[str, ...]) -> list[dict]: ...

    def classify_unresolved(self, site: dict) -> tuple[str, str]: ...

    def is_leaf(self, name: str, definition: dict, reason: str) -> bool: ...


@runtime_checkable
class DataFlowAdapter(Adapter, Protocol):
    """Optional Tier 2 adapter capability for intraprocedural typed data-flow."""

    def analyze_dataflow(self, plan_result: dict) -> None: ...


@dataclass(frozen=True)
class AdapterSpec:
    name: str
    extensions: tuple[str, ...]
    factory: Callable[..., Adapter]
    lsp_command: tuple[str, ...] | None = None
    lsp_encoding: str | None = None
    supports_dataflow: bool = False

    def create(
        self,
        root: Path,
        scope: Path,
        client: Client | None = None,
        *,
        planning: bool = True,
        collect_dataflow: bool = False,
    ) -> Adapter:
        return self.factory(
            root,
            scope,
            client,
            planning=planning,
            collect_dataflow=collect_dataflow,
        )
