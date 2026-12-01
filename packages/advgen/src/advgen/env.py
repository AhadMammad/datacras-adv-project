"""Settings shared by the workspace packages: .env handling and the source-database URLs."""
from __future__ import annotations

import json
import os

from .build import ROOT

MANIFEST = ROOT / "models" / "physical" / "manifest.json"


def read_dotenv() -> dict[str, str]:
    env = {}
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def env(key: str, default: str | None = None) -> str | None:
    """os.environ, then .env, then the default."""
    return os.environ.get(key) or read_dotenv().get(key) or default


def database_urls() -> dict[str, str]:
    """<DB>_URL from the environment or .env, else the docker-compose default for the instance port."""
    dotenv = read_dotenv()
    password = os.environ.get("PGPASSWORD") or dotenv.get("PGPASSWORD", "postgres")
    systems = json.loads(MANIFEST.read_text())["systems"]
    urls = {}
    for db, meta in systems.items():
        key = f"{db.upper()}_URL"
        urls[db] = (os.environ.get(key) or dotenv.get(key)
                    or f"postgresql://postgres:{password}@localhost:{meta['port']}/{db}")
    return urls
