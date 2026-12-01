"""advetl settings: config/advetl/advetl.yaml, overridden by ADVETL_<KEY> (environment, then .env), then CLI."""
from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

import yaml
from advgen.build import ROOT
from advgen.env import database_urls, read_dotenv

CONFIG = ROOT / "config" / "advetl" / "advetl.yaml"


def parse_duration(s: str) -> timedelta:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", str(s).strip())
    if not m:
        raise ValueError(f"bad duration {s!r} (use e.g. 90s, 10m, 2h)")
    return timedelta(seconds=float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)])


def parse_proxy(s: str) -> dict[str, str]:
    """'http://datanode:9864=http://localhost:9864,...' -> {from: to}."""
    out = {}
    for pair in filter(None, (p.strip() for p in (s or "").split(","))):
        src, _, dst = pair.partition("=")
        out[src.strip()] = dst.strip()
    return out


@dataclass(frozen=True)
class Settings:
    source_urls: dict[str, str]
    control_url: str
    control_schema: str
    webhdfs_url: str
    hdfs_uri: str
    hdfs_user: str
    webhdfs_data_proxy: dict[str, str]
    hive_host: str
    hive_port: int
    hive_auth: str
    hive_user: str
    hive_db_prefix: str
    lake_root: str
    spool_dir: Path
    lookback: timedelta
    workers: int
    csv_block_bytes: int
    row_group_rows: int
    file_target_bytes: int
    compression: str

    @property
    def staging_root(self) -> str:
        return f"{self.lake_root}/_staging"

    @property
    def webhdfs_host_port(self) -> tuple[str, int]:
        u = urlparse(self.webhdfs_url)
        return u.hostname or "localhost", u.port or 9870

    def replace(self, **changes) -> Settings:
        return dataclasses.replace(self, **changes)


CONVERT = {"webhdfs_data_proxy": parse_proxy, "lookback": parse_duration, "spool_dir": Path,
           "hive_port": int, "workers": int, "csv_block_bytes": int, "row_group_rows": int, "file_target_bytes": int}


def load_settings(**overrides) -> Settings:
    """Defaults from the YAML file; ADVETL_<KEY> wins even when set to an empty string; then `overrides`."""
    raw = yaml.safe_load(CONFIG.read_text()) or {}
    dotenv = read_dotenv()
    for key in list(raw):
        env_key = f"ADVETL_{key.upper()}"
        if env_key in os.environ:
            raw[key] = os.environ[env_key]
        elif env_key in dotenv:
            raw[key] = dotenv[env_key]
    raw.update({k: v for k, v in overrides.items() if v is not None})
    values = {k: CONVERT.get(k, str)(v) if not isinstance(v, (timedelta, dict, Path)) else v for k, v in raw.items()}
    return Settings(source_urls=database_urls(), **values)
