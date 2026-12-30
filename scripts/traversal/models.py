from dataclasses import dataclass
from enum import StrEnum


class Mode(StrEnum):
    FUNCTION = "function"
    ENTRYPOINT = "entrypoint"
    SUBSYSTEM = "subsystem"


class Action(StrEnum):
    EXPAND = "expand"
    REFERENCE = "reference"
    LEAF = "leaf"
    BOUNDARY = "boundary"
    UNRESOLVED = "unresolved"
    DISPATCH = "dispatch"
    EXCLUDED = "excluded"
    TRUNCATED = "truncated"


@dataclass(frozen=True)
class TraversalRequest:
    mode: Mode
    entrypoints: tuple[str, ...] = ()
    depth: int | None = None

    def __post_init__(self):
        if self.mode != Mode.SUBSYSTEM and len(self.entrypoints) != 1:
            raise ValueError(f"{self.mode} requires exactly one --entrypoint")
        if self.depth is not None and self.depth < 0:
            raise ValueError("depth must be nonnegative")
        if self.mode == Mode.FUNCTION and self.depth not in (None, 0):
            raise ValueError("function mode only supports depth 0")

    @property
    def limit(self) -> int | None:
        return 0 if self.mode == Mode.FUNCTION else self.depth
