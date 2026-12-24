"""Pack and restore panel backups that include SQLite DB and .env."""

from __future__ import annotations

import gzip
import io
import os
import zipfile
from pathlib import Path

PANEL_ENV_PATH = Path(os.environ.get("PANEL_ENV_PATH", "/host/panel.env"))
PANEL_ENV_FALLBACK_PATH = Path(os.environ.get("PANEL_ENV_FALLBACK_PATH", "/data/panel.env"))
BACKUP_DB_NAME = "panel.db"
BACKUP_ENV_NAME = ".env"


def env_paths() -> list[Path]:
    paths: list[Path] = []
    for path in (PANEL_ENV_PATH, PANEL_ENV_FALLBACK_PATH):
        if path not in paths:
            paths.append(path)
    return paths


def read_env_bytes() -> bytes:
    for path in env_paths():
        try:
            if path.is_file():
                return path.read_bytes()
        except OSError:
            continue
    return b""


def write_env_bytes(data: bytes) -> list[str]:
    written: list[str] = []
    if not data.strip():
        return written
    payload = data if data.endswith(b"\n") else data + b"\n"
    for path in env_paths():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
            written.append(str(path))
        except OSError:
            continue
    if not written:
        raise RuntimeError("Не удалось записать .env из бэкапа")
    return written


def build_backup_zip(db_path: Path, dest_zip: Path) -> Path:
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    env_bytes = read_env_bytes()
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(db_path, BACKUP_DB_NAME)
        if env_bytes:
            zf.writestr(BACKUP_ENV_NAME, env_bytes)
        else:
            zf.writestr(BACKUP_ENV_NAME, "# empty: host .env was not mounted\n")
    return dest_zip


def _zip_member(zf: zipfile.ZipFile, names: tuple[str, ...]) -> bytes | None:
    lower_map = {name.lower(): name for name in zf.namelist()}
    for candidate in names:
        real = lower_map.get(candidate.lower())
        if real:
            return zf.read(real)
    for name in zf.namelist():
        base = Path(name).name.lower()
        if base in {item.lower() for item in names}:
            return zf.read(name)
    return None


def unpack_backup_bytes(data: bytes) -> tuple[bytes, bytes | None, str]:
    """
    Returns (payload, env_bytes, format).
    format is zip|gzip|sqlite|json|unknown — payload is db/json bytes after unpack.
    """
    env_bytes: bytes | None = None
    raw = data
    fmt = "unknown"
    if len(raw) >= 2 and raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
        fmt = "gzip"
    if len(raw) >= 2 and raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            db_bytes = _zip_member(zf, (BACKUP_DB_NAME, "panel-backup.db"))
            env_bytes = _zip_member(zf, (BACKUP_ENV_NAME, "env", "panel.env"))
            if db_bytes is None:
                # Legacy: zip may contain a single .db file.
                for name in zf.namelist():
                    if name.lower().endswith(".db"):
                        db_bytes = zf.read(name)
                        break
            if db_bytes is None:
                raise ValueError("В архиве нет panel.db")
            raw = db_bytes
            fmt = "zip"
    if len(raw) >= 15 and raw.startswith(b"SQLite format 3"):
        return raw, env_bytes, "sqlite" if fmt == "unknown" else fmt
    return raw, env_bytes, "json" if fmt == "unknown" else fmt
