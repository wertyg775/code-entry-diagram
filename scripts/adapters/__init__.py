from adapters.protocol import Adapter, AdapterSpec
from adapters.registry import (
    create_adapter,
    detect_language,
    get_spec,
    list_languages,
    register,
)

__all__ = [
    "Adapter",
    "AdapterSpec",
    "create_adapter",
    "detect_language",
    "get_spec",
    "list_languages",
    "register",
]
