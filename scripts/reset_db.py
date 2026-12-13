"""Drop and recreate the public schema of the QA database (local QA only)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine, text  # noqa: E402

from app.main import DEFAULT_URL  # noqa: E402

url = os.environ.get("DATABASE_URL", DEFAULT_URL)
engine = create_engine(url, isolation_level="AUTOCOMMIT", future=True)
with engine.connect() as conn:
    conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
    conn.execute(text("CREATE SCHEMA public"))
print("schema reset:", url.rsplit("/", 1)[-1])
