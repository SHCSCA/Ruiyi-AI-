"""ASGI entry for the signed-in PostgreSQL-only workbench."""
import v6_focus

v6_focus.enable(independent=True)

from app import app  # noqa: E402

__all__ = ["app"]
