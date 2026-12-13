"""Vercel ASGI entrypoint for the FastAPI game backend."""
from api import create_app

app = create_app()
