"""Punto de entrada para uvicorn: construye la app real desde el entorno del proceso.

Arranque: uvicorn app.server:app --host 0.0.0.0 --port 8080
"""

import os

from app.config import Settings
from app.main import create_app
from app.runner import SubprocessRunner

settings = Settings.from_env(os.environ)
app = create_app(settings, SubprocessRunner(settings.claude_bin))
