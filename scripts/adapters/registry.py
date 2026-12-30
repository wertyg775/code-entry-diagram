import os
from collections import Counter
from pathlib import Path

from resolution.client import Client

from adapters.protocol import Adapter, AdapterSpec

_IGNORED_DIRS = {"__pycache__", "venv", "node_modules", "target", "build", "dist"}
_REGISTRY: dict[str, AdapterSpec] = {}
_BUILTINS_LOADED = False


def register(spec: AdapterSpec) -> None:
    _REGISTRY[spec.name] = spec


def _load_builtins() -> None:
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True

    def _python_factory(
        root: Path,
        scope: Path,
        client: Client | None = None,
        *,
        planning: bool = True,
        collect_dataflow: bool = False,
    ) -> Adapter:
        from extraction.python.facts import PythonSource

        nodes = {} if collect_dataflow else None
        return PythonSource(root, scope, client, planning=planning, call_nodes=nodes)

    register(
        AdapterSpec(
            name="python",
            extensions=(".py",),
            factory=_python_factory,
            lsp_command=("ty", "server"),
            lsp_encoding="utf-8",
            supports_dataflow=True,
        )
    )

    def _c_factory(
        root: Path,
        scope: Path,
        client: Client | None = None,
        *,
        planning: bool = True,
        collect_dataflow: bool = False,
    ) -> Adapter:
        from extraction.c.facts import CSource

        return CSource(root, scope, client, planning=planning)

    register(
        AdapterSpec(
            name="c",
            extensions=(".c", ".h"),
            factory=_c_factory,
            lsp_command=None,
            lsp_encoding=None,
            supports_dataflow=False,
        )
    )


def list_languages() -> list[str]:
    _load_builtins()
    return sorted(_REGISTRY)


def get_spec(language: str) -> AdapterSpec:
    _load_builtins()
    name = language.lower()
    if name not in _REGISTRY:
        available = ", ".join(sorted(_REGISTRY))
        raise ValueError(f"Unsupported language '{language}'. Available: {available}")
    return _REGISTRY[name]


def detect_language(root: Path, scope: Path) -> str:
    _load_builtins()
    root = root.resolve()
    target = (root / scope).resolve()
    if not target.is_relative_to(root) or not target.exists():
        raise ValueError(f"Expected a source path under {root}: {scope}")

    ext_to_lang = {ext: spec.name for spec in _REGISTRY.values() for ext in spec.extensions}
    counts: Counter[str] = Counter()

    if target.is_file():
        lang = ext_to_lang.get(target.suffix.lower())
        if not lang:
            raise ValueError(f"Could not detect language for file: {scope}")
        return lang

    for directory, dirs, files in os.walk(target):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in _IGNORED_DIRS)
        for filename in files:
            path = Path(directory) / filename
            if path.is_symlink():
                continue
            if lang := ext_to_lang.get(path.suffix.lower()):
                counts[lang] += 1

    if not counts:
        supported = ", ".join(sorted(_REGISTRY))
        raise ValueError(
            f"No supported source files found under {scope} (supported: {supported})"
        )

    ranked = counts.most_common(2)
    if len(ranked) == 2 and ranked[0][1] == ranked[1][1]:
        tied = ", ".join(
            sorted(lang for lang, count in counts.items() if count == ranked[0][1])
        )
        raise ValueError(
            f"Ambiguous language under {scope} ({tied}); specify --lang explicitly"
        )
    return ranked[0][0]


def create_adapter(
    root: Path,
    scope: Path,
    language: str | None = None,
    client: Client | None = None,
    *,
    planning: bool = True,
    collect_dataflow: bool = False,
) -> Adapter:
    resolved = language or detect_language(root, scope)
    spec = get_spec(resolved)
    return spec.create(
        root,
        scope,
        client,
        planning=planning,
        collect_dataflow=collect_dataflow,
    )
