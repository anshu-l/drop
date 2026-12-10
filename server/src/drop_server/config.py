"""Configuration: defaults < config.toml in the data dir < DROP_* environment variables."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

APP_SUPPORT = Path.home() / "Library" / "Application Support" / "Drop"
REPO_ROOT = Path(__file__).resolve().parents[3]

MiB = 1024 * 1024


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8765
    data_dir: Path = APP_SUPPORT
    log_dir: Path = Path.home() / "Library" / "Logs" / "Drop"
    web_dir: Path = REPO_ROOT / "web"
    # Where finished files go: <dest_root>/YYYY-MM-DD/<name>
    dest_root: Path = Path.home() / "Drop"
    # True: <dest_root>/YYYY-MM-DD/<name>. False: every file straight into <dest_root>/<name>.
    day_folders: bool = True
    # If dest_root lives on a drive, the mount point that must be present (auto for /Volumes/<name>/...).
    dest_volume: Path | None = None
    # When the destination drive is missing at publish time: "fallback" -> publish into fallback_root,
    # "hold" -> keep the verified file on the internal disk and publish when the drive returns.
    missing_drive: str = "fallback"
    fallback_root: Path = Path.home() / "Drop"
    # Partial uploads with no progress for this long are removed (PRD default: 7 days).
    expiry_seconds: float = 7 * 24 * 3600
    # Finished upload rows older than this are pruned from the server DB (the duplicate index is kept).
    history_seconds: float = 30 * 24 * 3600
    sweep_interval: float = 3600
    # Upload tuning sent to the phone (defaults set from docs/benchmarks).
    chunk_size: int = 8 * MiB
    parallel: int = 4
    max_chunk_size: int = 64 * MiB
    min_chunk_size: int = 256 * 1024
    max_file_size: int = 1024 * 1024 * MiB  # 1 TiB sanity limit
    # Free space that must remain on the disk after accepting a file.
    reserve_bytes: int = 512 * MiB
    # Seconds the /complete request waits for verification before answering "verifying".
    complete_wait: float = 20.0
    notify: bool = True
    caffeinate: bool = True
    # Seconds without chunk activity before caffeinate is released.
    awake_idle: float = 60.0
    # Seconds of quiet before a "N files saved" batch notification is sent.
    notify_batch_delay: float = 5.0
    pair_code_ttl: float = 600.0
    # Extra test-only behaviour (never enabled by install).
    test_hooks: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / "drop.db"

    @property
    def internal_staging(self) -> Path:
        return self.data_dir / "staging"

    @property
    def held_dir(self) -> Path:
        return self.data_dir / "held"

    def effective_dest_volume(self) -> Path | None:
        if self.dest_volume:
            return Path(self.dest_volume)
        parts = Path(self.dest_root).parts
        if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
            return Path("/", "Volumes", parts[2])
        return None


_PATH_FIELDS = {"data_dir", "log_dir", "web_dir", "dest_root", "dest_volume", "fallback_root"}


def _coerce(name: str, typ, value):
    if value is None:
        return None
    if name in _PATH_FIELDS:
        return Path(os.path.expanduser(str(value)))
    if typ in (bool, "bool"):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if typ in (int, "int"):
        return int(value)
    if typ in (float, "float"):
        return float(value)
    return str(value)


def load_config(env: dict | None = None) -> Config:
    env = dict(os.environ if env is None else env)
    cfg = Config()
    types = {f.name: f.type for f in fields(Config)}
    data_dir = env.get("DROP_DATA_DIR")
    if data_dir:
        cfg.data_dir = Path(os.path.expanduser(data_dir))
    toml_path = cfg.data_dir / "config.toml"
    if toml_path.exists():
        with open(toml_path, "rb") as fh:
            data = tomllib.load(fh)
        for key, value in data.items():
            if key in types:
                setattr(cfg, key, _coerce(key, _typename(types[key]), value))
    for key in types:
        env_key = "DROP_" + key.upper()
        if env_key in env:
            setattr(cfg, key, _coerce(key, _typename(types[key]), env[env_key]))
    if cfg.missing_drive not in ("fallback", "hold"):
        cfg.missing_drive = "fallback"
    if cfg.host not in ("127.0.0.1", "::1", "localhost"):
        # FR-21: the server only ever listens on loopback; tailscale serve publishes it to the tailnet.
        raise ValueError("Drop only binds to 127.0.0.1; use `tailscale serve` to publish it")
    return cfg


def _typename(t) -> str:
    s = t if isinstance(t, str) else getattr(t, "__name__", str(t))
    for name in ("bool", "int", "float"):
        if s == name:
            return name
    return s


CONFIG_TEMPLATE = """# Drop server configuration. Restart Drop after editing (scripts/stop && scripts/start).
# Where finished files go. Files land in <dest_root>/YYYY-MM-DD/ (or straight in dest_root
# with day_folders = false). Same-name files are never overwritten: they become "name (2).ext".
dest_root = "{dest_root}"
day_folders = true
# For an external drive use e.g. dest_root = "/Volumes/MyDrive/Drop".
# If the drive is missing when a file is ready: "fallback" saves it to fallback_root,
# "hold" keeps it safe on the internal disk and moves it when the drive returns.
missing_drive = "fallback"
fallback_root = "{fallback_root}"
port = {port}
"""
