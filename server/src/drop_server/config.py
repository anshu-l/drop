"""Configuration: defaults < config.toml in the data dir < DROP_* environment variables."""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

APP_SUPPORT = Path.home() / "Library" / "Application Support" / "Drop"
REPO_ROOT = Path(__file__).resolve().parents[3]


def _default_web_dir() -> Path:
    # From the repo: <repo>/web. Inside Drop.app: Resources/runtime/web, next to the app's Python.
    repo = REPO_ROOT / "web"
    if (repo / "index.html").is_file():
        return repo
    return Path(sys.prefix).parent / "web"

MiB = 1024 * 1024


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8765
    data_dir: Path = APP_SUPPORT
    log_dir: Path = Path.home() / "Library" / "Logs" / "Drop"
    web_dir: Path = field(default_factory=_default_web_dir)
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


# --------------------------------------------------------------------------- editing config.toml (Mac app)
# The settings the Mac app may change. Everything else is edited by hand.
EDITABLE = {"dest_root": "path", "fallback_root": "path", "day_folders": "bool", "missing_drive": "choice"}
# macOS privacy protection (TCC) blocks the launchd agent from these folders (decision D-015).
PROTECTED_DIRS = ("Desktop", "Documents", "Downloads")


class ConfigError(ValueError):
    pass


def _norm(path: Path | str) -> str:
    """Compare paths the way APFS does: case-insensitively, and with the Data volume's alias removed."""
    s = os.path.normpath(str(path))
    if s.startswith("/System/Volumes/Data/"):
        s = s[len("/System/Volumes/Data"):]
    return s.casefold()


def check_folder(value: str, home: Path | None = None) -> Path:
    """A destination folder the background server can actually write to."""
    raw = os.path.expanduser(str(value or "").strip())
    p = Path(raw)
    if not raw or not p.is_absolute():
        raise ConfigError("Choose a full folder path.")
    home = home or Path.home()

    def refuse_protected(cand: Path) -> None:
        c = _norm(cand)
        for name in PROTECTED_DIRS:
            prot = _norm(home / name)
            if c == prot or c.startswith(prot + "/"):
                raise ConfigError(f"macOS does not let background programs save into {name}. "
                                  "Choose a folder outside Desktop, Documents and Downloads.")

    # By name first: resolving a path inside a protected folder would itself trigger a macOS privacy prompt.
    refuse_protected(p)
    refuse_protected(Path(os.path.realpath(p)))  # a symlink elsewhere that points into one
    if p.exists() and not p.is_dir():
        raise ConfigError(f"{p} is a file, not a folder.")
    # The server creates missing folders when it saves, so the nearest existing one must be writable.
    # Exception: an external drive that is not plugged in right now (a supported state, see missing_drive).
    near = p
    while not near.exists() and near != near.parent:
        near = near.parent
    drive_missing = len(p.parts) >= 3 and p.parts[1] == "Volumes" and near == Path("/Volumes")
    if not drive_missing and not os.access(near, os.W_OK | os.X_OK):
        raise ConfigError(f"Drop can't write to {near}. Choose a folder you own.")
    return p


def _toml_value(key: str, value) -> str:
    kind = EDITABLE[key]
    if kind == "bool":
        if isinstance(value, bool):
            return "true" if value else "false"
        v = str(value).strip().lower()
        if v in ("1", "true", "yes", "on"):
            return "true"
        if v in ("0", "false", "no", "off"):
            return "false"
        raise ConfigError(f"{key} must be true or false.")
    if kind == "choice":
        v = str(value).strip()
        if v not in ("fallback", "hold"):
            raise ConfigError("missing_drive must be fallback or hold.")
        return json.dumps(v)
    # JSON string escapes are valid TOML basic-string escapes.
    return json.dumps(str(check_folder(value)), ensure_ascii=False)


def overlaps(a: Path | str, b: Path | str) -> bool:
    """a and b are the same folder, or one is inside the other."""
    x, y = _norm(os.path.realpath(a)), _norm(os.path.realpath(b))
    return x == y or x.startswith(y.rstrip("/") + "/") or y.startswith(x.rstrip("/") + "/")


def set_config_value(data_dir: Path, key: str, value) -> None:
    """Change one setting in config.toml, keeping every other line and comment. Atomic."""
    if key not in EDITABLE:
        raise ConfigError(f"{key} can't be changed here. Edit {Path(data_dir) / 'config.toml'} by hand.")
    line = f"{key} = {_toml_value(key, value)}"
    if EDITABLE[key] == "path":
        # Drop cleans its own folders (staging, held files, uninstall): received files must never live there.
        chosen = check_folder(value)
        for own in (Path(data_dir), Path(load_config().log_dir)):
            if overlaps(chosen, own):
                raise ConfigError(f"Choose a folder outside Drop's own folder ({own}).")
    path = Path(data_dir) / "config.toml"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pat = re.compile(rf"^\s*{re.escape(key)}\s*=")
    out, replaced = [], False
    for old in lines:
        if pat.match(old):
            if not replaced:
                out.append(line)
                replaced = True
            continue
        out.append(old)
    if not replaced:
        # Top-level keys must come before any [table] header, or TOML files them under that table.
        first_table = next((i for i, x in enumerate(out) if re.match(r"^\s*\[", x)), len(out))
        out.insert(first_table, line)
    text = "\n".join(out) + "\n"
    if tomllib.loads(text).get(key) is None:  # never write a file the server reads differently
        raise ConfigError(f"Could not place {key} in {path}. Edit it by hand.")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("config.toml.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


CONFIG_TEMPLATE = """# Drop server configuration. After editing, click Restart in the Drop app (or: scripts/stop && scripts/start).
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
