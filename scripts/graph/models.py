from dataclasses import dataclass, field
from typing import Protocol


class Source(Protocol):
    def signature(self, name: str) -> dict: ...

    def body(self, name: str) -> dict: ...

    def boundary(self, name: str) -> str | None: ...


@dataclass
class CallGraph:
    definitions: dict[str, dict] = field(default_factory=dict)
    bodies: dict[str, dict] = field(default_factory=dict)
    boundaries: dict[str, str] = field(default_factory=dict)
    depths: dict[str, int] = field(default_factory=dict)
