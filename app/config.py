"""Configuration from environment variables. Secrets never live in code."""
import os
from pathlib import Path

ENV = os.getenv("ENV", "development")
IS_PROD = ENV == "production"
SECRET_KEY = os.getenv("SECRET_KEY")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL")
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "data/uploads"))
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        Path("data").mkdir(exist_ok=True)
        return "sqlite:///./data/app.db"
    # Railway hands out postgres:// URLs; SQLAlchemy 2 + psycopg 3 wants this form.
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def validate() -> str:
    """Return the secret key to use, or refuse to start in production without one."""
    if IS_PROD and not SECRET_KEY:
        raise RuntimeError("SECRET_KEY must be set when ENV=production")
    return SECRET_KEY or "dev-only-insecure-key"
