from .handler import MemoryStore, get_default_store, handler

# Keep both ``from refunds import handler`` and the documented
# ``refunds.handler.handler`` module-style attribute path usable.
handler.handler = handler  # type: ignore[attr-defined]

__all__ = ["handler", "MemoryStore", "get_default_store"]
