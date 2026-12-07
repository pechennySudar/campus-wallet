"""Entry point kept at the lab path: `uvicorn app.main:app`. Routes live in app/server.py."""
from .server import app

__all__ = ["app"]
