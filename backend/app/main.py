import csv
import gzip
import io
import json
import logging
import os
import shutil
import string
import tempfile
import threading
import time
import re
import hmac
import hashlib
import base64
import secrets
import socket
import sqlite3
import urllib.request
from urllib.parse import parse_qs, quote, urlparse
import ipaddress
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi import Request
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import Boolean, DateTime, Integer, String, Text, and_, case, create_engine, delete, event, func, or_, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.vless_singbox import (
    build_singbox_config,
    build_singbox_config_nodes,
    load_nodes_cache,
    nodes_fingerprint,
    parse_subscription_body,
    parse_vless_url,
    serialize_nodes_cache,
    singbox_config_direct_only,
)


DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:////data/panel.db")
PROXY_CONFIG_PATH = Path(os.environ.get("PROXY_CONFIG_PATH", "/opt/proxy/conf/3proxy.cfg"))
PROXY_LOG_PATH = Path(os.environ.get("PROXY_LOG_PATH", "/opt/proxy/logs/traffic.log"))
SINGBOX_CONFIG_PATH = Path(os.environ.get("SINGBOX_CONFIG_PATH", "/opt/sing-box/config.json"))
SINGBOX_SOCKS_HOST = os.environ.get("SINGBOX_SOCKS_HOST", "sing-box")
SINGBOX_SOCKS_PORT = int(os.environ.get("SINGBOX_SOCKS_PORT", "1080"))
MTPROTO_CONFIG_PATH = Path(os.environ.get("MTPROTO_CONFIG_PATH", "/opt/mtproto/config.toml"))
BACKUP_DIR = Path("/data/backups")
PANEL_SECRET_KEY = os.environ.get("PANEL_SECRET_KEY", "change-me-in-production")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
TELEGRAM_TOPIC_ID = os.environ.get("TELEGRAM_TOPIC_ID", "").strip()
# Отправка в Telegram через sing-box SOCKS (VLESS). Без этого api.telegram.org с хоста недоступен.
TELEGRAM_VIA_SOCKS = os.environ.get("TELEGRAM_VIA_SOCKS", "true").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TELEGRAM_BACKUP_DIR = Path(os.environ.get("TELEGRAM_BACKUP_DIR", "/data/backups/telegram"))
TELEGRAM_BACKUP_TZ = os.environ.get("TELEGRAM_BACKUP_TZ", "Europe/Moscow").strip() or "Europe/Moscow"
PROXY_PUBLIC_HOST = os.environ.get("PROXY_PUBLIC_HOST", "auto")
MTPROTO_PUBLIC_HOST = os.environ.get("MTPROTO_PUBLIC_HOST", "").strip()
PROXY_PUBLIC_SOCKS_PORT = int(os.environ.get("PROXY_PUBLIC_SOCKS_PORT", "11080"))
PROXY_PUBLIC_HTTP_PORT = int(os.environ.get("PROXY_PUBLIC_HTTP_PORT", "13128"))
PROXY_LOGDUMP_BYTES = int(os.environ.get("PROXY_LOGDUMP_BYTES", "65536"))
TRAFFIC_POLL_INTERVAL_SECONDS = float(os.environ.get("TRAFFIC_POLL_INTERVAL_SECONDS", "8.0"))
TRAFFIC_SAMPLING_INTERVAL_SECONDS = int(os.environ.get("TRAFFIC_SAMPLING_INTERVAL_SECONDS", "180"))
TRAFFIC_SAMPLES_PER_USER = os.environ.get("TRAFFIC_SAMPLES_PER_USER", "false").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TRAFFIC_EVENTS_ENABLED = os.environ.get("TRAFFIC_EVENTS_ENABLED", "false").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
TRAFFIC_EVENTS_RETENTION_HOURS = int(os.environ.get("TRAFFIC_EVENTS_RETENTION_HOURS", "6"))
CONNECTION_STATS_INTERVAL_SECONDS = float(os.environ.get("CONNECTION_STATS_INTERVAL_SECONDS", "20"))
MTPROTO_POLL_INTERVAL_SECONDS = float(os.environ.get("MTPROTO_POLL_INTERVAL_SECONDS", "20"))
MTPROTO_INTERNAL_PORT = int(os.environ.get("MTPROTO_INTERNAL_PORT", "3443"))
MTPROTO_PUBLIC_PORT = int(os.environ.get("MTPROTO_PUBLIC_PORT", "2053"))
MTPROTO_FAKE_TLS_DOMAIN = os.environ.get("MTPROTO_FAKE_TLS_DOMAIN", "yandex.ru")
MTPROTO_SECRET_MODE = os.environ.get("MTPROTO_SECRET_MODE", "faketls").strip().lower()
MTPROTO_STATS_URL = os.environ.get("MTPROTO_STATS_URL", "http://mtproto:9090/stats")
# Telegram WEB-прокси (telemt transport="web"). TLS на :443 терминирует Caddy, telemt слушает plain HTTP.
WEB_PROXY_ENABLED = os.environ.get("WEB_PROXY_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
WEB_PROXY_PUBLIC_HOST = (os.environ.get("WEB_PROXY_PUBLIC_HOST", "") or MTPROTO_PUBLIC_HOST).strip().lower()
WEB_PROXY_PUBLIC_IP = os.environ.get("WEB_PROXY_PUBLIC_IP", "").strip()
WEB_PROXY_INTERNAL_PORT = int(os.environ.get("WEB_PROXY_INTERNAL_PORT", "18080"))
WEB_PROXY_TRUSTED_CIDR = os.environ.get("WEB_PROXY_TRUSTED_CIDR", "10.210.99.20/32").strip()
WEB_PROXY_CARRIER = os.environ.get("WEB_PROXY_CARRIER", "https").strip() or "https"
WEB_PROXY_DECOY_DIR = os.environ.get("WEB_PROXY_DECOY_DIR", "/config/web-decoy").strip()
WEB_PROXY_BASE_PATH = os.environ.get("WEB_PROXY_BASE_PATH", "telegram/web").strip().strip("/")
ACCESS_RESYNC_INTERVAL_SECONDS = float(os.environ.get("ACCESS_RESYNC_INTERVAL_SECONDS", "30"))
VLESS_CHAIN_PROBE_TIMEOUT = float(os.environ.get("VLESS_CHAIN_PROBE_TIMEOUT", "4"))
VLESS_CHAIN_PROBE_HOST = os.environ.get("VLESS_CHAIN_PROBE_HOST", "1.1.1.1").strip()
VLESS_CHAIN_PROBE_PORT = int(os.environ.get("VLESS_CHAIN_PROBE_PORT", "443"))
VLESS_SUBSCRIPTION_INTERVAL_SECONDS = int(
    os.environ.get("VLESS_SUBSCRIPTION_INTERVAL_SECONDS", "3600")
)
DOCKER_SOCKET_PATH = os.environ.get("DOCKER_SOCKET_PATH", "/var/run/docker.sock")
AUTO_RESTART_VLESS_SERVICES = (
    os.environ.get("AUTO_RESTART_VLESS_SERVICES", "true").strip().lower() in ("1", "true", "yes", "on")
)
VLESS_RESTART_SERVICES = tuple(
    s.strip() for s in os.environ.get("VLESS_RESTART_SERVICES", "sing-box,proxy,mtproto").split(",") if s.strip()
)
PRUNE_TRAFFIC_EVENTS_MAX_ROWS = int(os.environ.get("PRUNE_TRAFFIC_EVENTS_MAX_ROWS", "50000"))
PRUNE_TRAFFIC_EVENTS_CHUNK = int(os.environ.get("PRUNE_TRAFFIC_EVENTS_CHUNK", "50000"))
# Семплы для графиков: API смотрит максимум на 24 ч; старше — мёртвый вес. 0 = не удалять.
TRAFFIC_SAMPLES_RETENTION_HOURS = int(os.environ.get("TRAFFIC_SAMPLES_RETENTION_HOURS", "24"))
TRAFFIC_SAMPLES_PRUNE_CHUNK = int(os.environ.get("TRAFFIC_SAMPLES_PRUNE_CHUNK", "10000"))
TRAFFIC_SAMPLES_PRUNE_MAX_BATCHES = int(os.environ.get("TRAFFIC_SAMPLES_PRUNE_MAX_BATCHES", "50"))
SQLITE_VACUUM_INTERVAL_SECONDS = int(os.environ.get("SQLITE_VACUUM_INTERVAL_SECONDS", "86400"))
ONLINE_LOOKBACK_SECONDS = int(os.environ.get("ONLINE_LOOKBACK_SECONDS", "300"))
ONLINE_MIN_SPAN_SECONDS = int(os.environ.get("ONLINE_MIN_SPAN_SECONDS", "60"))
CONNECTION_SESSION_TTL_SECONDS = int(os.environ.get("CONNECTION_SESSION_TTL_SECONDS", "120"))
SESSION_COOKIE_NAME = "panel_session"
# IP allowlist for panel/API. Non-empty = enforce. Sources: PANEL_ALLOW_IPS + /data/panel_allow_ips.txt
PANEL_ALLOW_IPS_RAW = os.environ.get("PANEL_ALLOW_IPS", "").strip()
PANEL_ALLOW_IPS_FILE = Path(os.environ.get("PANEL_ALLOW_IPS_FILE", "/data/panel_allow_ips.txt"))
PANEL_OPERATORS_FILE = Path(os.environ.get("PANEL_OPERATORS_FILE", "/data/panel_operators.json"))
PANEL_TRUST_X_FORWARDED_FOR = (
    os.environ.get("PANEL_TRUST_X_FORWARDED_FOR", "false").strip().lower() in ("1", "true", "yes", "on")
)
_allow_nets_cache: tuple[float, tuple] | None = None
_ALLOW_NETS_TTL = 5.0
_operators_cache: tuple[float, dict[str, dict]] | None = None
_OPERATORS_TTL = 5.0
_vacuum_last_ts: float = 0.0
SESSION_TTL_SECONDS = 12 * 60 * 60
MAX_IMPORT_ROWS = 500
_MTPROTO_AD_TAG_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)

IMPORT_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "username": ("username", "логин", "user", "login"),
    "password": ("password", "пароль", "pass"),
    "allow_http": ("allow_http", "http"),
    "allow_mtproto": ("allow_mtproto", "mtproto"),
    "allow_web": ("allow_web", "web", "webproxy"),
    "expires_at": ("expires_at", "expires", "действует_до", "действуетдо"),
    "traffic_limit_gb": ("traffic_limit_gb", "limit_gb", "лимит_gb", "лимитгб", "лимит"),
}

IMPORT_TEMPLATE_CSV = """\ufeffusername;password;allow_http;allow_mtproto;expires_at;traffic_limit_gb
import_example1;;да;нет;2030-12-31T23:59:59+00:00;10
import_example2;;да;нет;;
"""

_public_ip_cache: str | None = None


class Base(DeclarativeBase):
    pass


class ProxyUser(Base):
    __tablename__ = "proxy_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password: Mapped[str] = mapped_column(String(128))
    allow_http: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_socks5: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_mtproto: Mapped[bool] = mapped_column(Boolean, default=False)
    # Telegram WEB-прокси (tg://webproxy) через telemt WEB listener; использует тот же секрет, что MTProto.
    allow_web: Mapped[bool] = mapped_column(Boolean, default=False)
    session_limit_per_protocol: Mapped[int] = mapped_column(Integer, default=5)
    mtproto_secret: Mapped[str | None] = mapped_column(String(256), nullable=True)
    mtproto_ad_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    mtproto_ad_channel: Mapped[str | None] = mapped_column(String(512), nullable=True)
    mtproto_ad_tag: Mapped[str | None] = mapped_column(String(32), nullable=True)
    traffic_in_bytes: Mapped[int] = mapped_column(Integer, default=0)
    traffic_out_bytes: Mapped[int] = mapped_column(Integer, default=0)
    traffic_bytes: Mapped[int] = mapped_column(Integer, default=0)
    requests_count: Mapped[int] = mapped_column(Integer, default=0)
    connections_http: Mapped[int] = mapped_column(Integer, default=0)
    connections_http_ips: Mapped[int] = mapped_column(Integer, default=0)
    connections_socks5: Mapped[int] = mapped_column(Integer, default=0)
    connections_socks5_ips: Mapped[int] = mapped_column(Integer, default=0)
    connections_mtproto: Mapped[int] = mapped_column(Integer, default=0)
    connections_mtproto_ips: Mapped[int] = mapped_column(Integer, default=0)
    first_connection_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_online_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    online_window_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    traffic_limit_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)


class PanelSettings(Base):
    __tablename__ = "panel_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    vless_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    vless_link: Mapped[str | None] = mapped_column(String(4096), nullable=True)
    # link | subscription
    vless_source: Mapped[str] = mapped_column(String(32), default="link")
    vless_subscription_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON-кэш последних рабочих узлов (parsed), если URL подписки недоступен.
    vless_subscription_cache: Mapped[str | None] = mapped_column(Text, nullable=True)
    vless_subscription_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    vless_subscription_last_status: Mapped[str | None] = mapped_column(String(512), nullable=True)
    vless_subscription_node_count: Mapped[int] = mapped_column(Integer, default=0)
    # После смены ссылки sing-box нужно перезапустить — иначе процесс держит старый JSON (часто direct), а прога SOCKS всё равно ОК.
    vless_singbox_restart_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    # Telegram-бэкапы через VLESS/SOCKS (расписание — локальное время Europe/Moscow, HH:MM через запятую).
    telegram_backup_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    telegram_backup_schedule: Mapped[str] = mapped_column(String(128), default="09:00,20:00")
    telegram_backup_retention_days: Mapped[int] = mapped_column(Integer, default=7)
    telegram_backup_last_slot: Mapped[str | None] = mapped_column(String(32), nullable=True)


class TrafficState(Base):
    __tablename__ = "traffic_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    file_offset: Mapped[int] = mapped_column(Integer, default=0)
    last_sample_ts: Mapped[int] = mapped_column(Integer, default=0)


class MTProtoUserState(Base):
    __tablename__ = "mtproto_user_state"

    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_in_bytes: Mapped[int] = mapped_column(Integer, default=0)
    last_out_bytes: Mapped[int] = mapped_column(Integer, default=0)
    last_connections: Mapped[int] = mapped_column(Integer, default=0)


class TrafficSample(Base):
    __tablename__ = "traffic_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    traffic_in_bytes: Mapped[int] = mapped_column(Integer, default=0)
    traffic_out_bytes: Mapped[int] = mapped_column(Integer, default=0)
    traffic_bytes: Mapped[int] = mapped_column(Integer, default=0)


class TrafficEvent(Base):
    """Сырые записи из лога 3proxy (хранятся в БД вместо опоры только на файл)."""
    __tablename__ = "traffic_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), index=True)
    bytes_in: Mapped[int] = mapped_column(Integer, default=0)
    bytes_out: Mapped[int] = mapped_column(Integer, default=0)
    logged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


class ProxyActiveSession(Base):
    """Активная HTTP/SOCKS-сессия 3proxy (client_ip:client_port), обновляется из лога."""
    __tablename__ = "proxy_active_sessions"

    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    protocol: Mapped[str] = mapped_column(String(16), primary_key=True)
    session_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    client_ip: Mapped[str] = mapped_column(String(64), default="")
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def _configure_sqlite_connection(dbapi_conn, _connection_record) -> None:
    if not DATABASE_URL.startswith("sqlite"):
        return
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


if DATABASE_URL.startswith("sqlite"):
    event.listen(engine, "connect", _configure_sqlite_connection)

templates = Jinja2Templates(directory="/app/templates")


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str | None = Field(default=None, max_length=128)
    allow_http: bool = True
    allow_mtproto: bool = False
    allow_web: bool = False
    mtproto_ad_enabled: bool = False
    mtproto_ad_channel: str | None = Field(default=None, max_length=512)
    mtproto_ad_tag: str | None = Field(default=None, max_length=32)
    expires_at: datetime | None = None
    traffic_limit_bytes: int | None = Field(default=None, ge=0)

    @field_validator("username")
    @classmethod
    def username_clean(cls, value: str) -> str:
        value = value.strip()
        if ":" in value or "|" in value or " " in value:
            raise ValueError("username must not contain spaces, ':' or '|'")
        return value

    @field_validator("password")
    @classmethod
    def password_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if ":" in value or "|" in value:
            raise ValueError("password must not contain ':' or '|'")
        if len(value) < 3:
            raise ValueError("password must be at least 3 characters when set")
        return value

    @field_validator("mtproto_ad_channel")
    @classmethod
    def mtproto_ad_channel_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("mtproto_ad_tag")
    @classmethod
    def mtproto_ad_tag_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower()
        return value or None

    @field_validator("allow_http")
    @classmethod
    def protocol_guard(cls, value: bool) -> bool:
        return value


class UserUpdate(BaseModel):
    password: str | None = Field(default=None, min_length=3, max_length=128)
    allow_http: bool | None = None
    allow_mtproto: bool | None = None
    allow_web: bool | None = None
    regenerate_mtproto_secret: bool = False
    mtproto_ad_enabled: bool | None = None
    mtproto_ad_channel: str | None = Field(default=None, max_length=512)
    mtproto_ad_tag: str | None = Field(default=None, max_length=32)
    expires_at: datetime | None = None
    traffic_limit_bytes: int | None = Field(default=None, ge=0)

    @field_validator("password")
    @classmethod
    def password_clean(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if ":" in value or "|" in value:
            raise ValueError("password must not contain ':' or '|'")
        return value

    @field_validator("mtproto_ad_channel")
    @classmethod
    def mtproto_ad_channel_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("mtproto_ad_tag")
    @classmethod
    def mtproto_ad_tag_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lower()
        return value or None


class VlessSettingsOut(BaseModel):
    vless_enabled: bool
    vless_link: str | None = None
    vless_source: str = "link"
    vless_subscription_url: str | None = None
    vless_subscription_updated_at: datetime | None = None
    vless_subscription_last_status: str | None = None
    vless_subscription_node_count: int = 0
    vless_active: bool = False
    # Цепочка к клиентам: конфиг на диске = VLESS, прога OK, нет ожидания рестарта sing-box.
    vless_clients_chained: bool = False
    vless_singbox_restart_pending: bool = False


class VlessSettingsUpdate(BaseModel):
    vless_enabled: bool
    vless_link: str | None = None
    vless_source: str = "link"
    vless_subscription_url: str | None = None


class TelegramBackupSettingsOut(BaseModel):
    enabled: bool
    schedule: str
    retention_days: int
    timezone: str
    last_slot: str | None = None
    telegram_configured: bool
    via_socks: bool


class TelegramBackupSettingsUpdate(BaseModel):
    enabled: bool = True
    schedule: str = Field(default="09:00,20:00", max_length=128)
    retention_days: int = Field(default=7, ge=1, le=90)


class UserChartOptionOut(BaseModel):
    id: int
    username: str


class UserOut(BaseModel):
    id: int
    username: str
    password: str
    allow_http: bool
    allow_mtproto: bool
    allow_web: bool = False
    mtproto_secret: str | None
    mtproto_ad_enabled: bool
    mtproto_ad_channel: str | None
    mtproto_ad_tag: str | None
    traffic_in_bytes: int
    traffic_out_bytes: int
    traffic_bytes: int
    requests_count: int
    connections_http: int = 0
    connections_http_ips: int = 0
    connections_mtproto: int = 0
    connections_mtproto_ips: int = 0
    connections_total: int = 0
    connections_total_ips: int = 0
    first_connection_at: datetime | None = None
    last_online_at: datetime | None = None
    created_at: datetime
    expires_at: datetime | None
    traffic_limit_bytes: int | None
    access_allowed: bool
    is_online: bool
    is_idle: bool = False


class UsersPageOut(BaseModel):
    items: list[UserOut]
    total: int
    page: int
    per_page: int
    online_total: int = 0


class UserCreatedOut(UserOut):
    password_generated: bool


class ImportRowError(BaseModel):
    row: int
    detail: str


class ImportUserResult(BaseModel):
    row: int
    username: str
    id: int
    password: str
    password_generated: bool


class ImportUsersOut(BaseModel):
    created: int
    errors: list[ImportRowError]
    results: list[ImportUserResult]


class LoginRequest(BaseModel):
    username: str
    password: str


class PanelOperatorOut(BaseModel):
    username: str
    username_prefix: str
    password: str


class PanelOperatorCreate(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str | None = Field(default=None, max_length=128)
    username_prefix: str = Field(min_length=1, max_length=64)

    @field_validator("username")
    @classmethod
    def operator_username_clean(cls, value: str) -> str:
        value = value.strip()
        if not value or " " in value or ":" in value or "|" in value or "/" in value:
            raise ValueError("invalid username")
        return value

    @field_validator("password")
    @classmethod
    def operator_password_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if len(value) < 6:
            raise ValueError("password must be at least 6 characters")
        return value

    @field_validator("username_prefix")
    @classmethod
    def operator_prefix_clean(cls, value: str) -> str:
        value = value.strip()
        if not value or " " in value or ":" in value or "|" in value:
            raise ValueError("invalid username_prefix")
        return value


class PanelOperatorUpdate(BaseModel):
    password: str | None = Field(default=None, max_length=128)
    username_prefix: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("password")
    @classmethod
    def operator_password_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if len(value) < 6:
            raise ValueError("password must be at least 6 characters")
        return value

    @field_validator("username_prefix")
    @classmethod
    def operator_prefix_clean(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value or " " in value or ":" in value or "|" in value:
            raise ValueError("invalid username_prefix")
        return value


class TrafficSeriesPoint(BaseModel):
    captured_at: datetime
    traffic_in_bytes: int
    traffic_out_bytes: int
    traffic_bytes: int


class TrafficPeriodSummary(BaseModel):
    traffic_in_bytes: int
    traffic_out_bytes: int
    traffic_bytes: int


class TrafficSummaryOut(BaseModel):
    all_time: TrafficPeriodSummary
    month: TrafficPeriodSummary
    month_label: str
    month_start: datetime
    month_end: datetime
    first_connection_at: datetime | None = None


class ConnectionTotalsOut(BaseModel):
    connections_http: int
    connections_http_ips: int = 0
    connections_mtproto: int
    connections_mtproto_ips: int = 0
    connections_total: int
    connections_total_ips: int = 0
    users_with_connections: int


class ConnectionUserOut(BaseModel):
    id: int
    username: str
    allow_http: bool
    allow_mtproto: bool
    allow_web: bool = False
    connections_http: int
    connections_http_ips: int = 0
    connections_mtproto: int
    connections_mtproto_ips: int = 0
    connections_total: int
    connections_total_ips: int = 0
    is_online: bool


class ConnectionsPageOut(BaseModel):
    totals: ConnectionTotalsOut
    items: list[ConnectionUserOut]
    total: int
    page: int
    per_page: int


_MONTHS_GENITIVE_RU = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def calendar_month_bounds_utc(now: datetime | None = None) -> tuple[datetime, datetime, str]:
    """Границы текущего календарного месяца (UTC): [start, end), подпись «1–31 мая 2026»."""
    now = now or datetime.now(timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if month_start.month == 12:
        next_month = month_start.replace(year=month_start.year + 1, month=1)
    else:
        next_month = month_start.replace(month=month_start.month + 1)
    last_day = (next_month - timedelta(days=1)).day
    label = f"1–{last_day} {_MONTHS_GENITIVE_RU[month_start.month - 1]} {month_start.year}"
    return month_start, next_month, label


def aggregate_users_traffic_totals(
    db: Session, *, username_prefix: str | None = None
) -> tuple[int, int, int]:
    stmt = select(
        func.coalesce(func.sum(ProxyUser.traffic_in_bytes), 0),
        func.coalesce(func.sum(ProxyUser.traffic_out_bytes), 0),
        func.coalesce(func.sum(ProxyUser.traffic_bytes), 0),
    )
    if username_prefix:
        stmt = stmt.where(_username_prefix_filter(username_prefix))
    row = db.execute(stmt).one()
    return int(row[0]), int(row[1]), int(row[2])


def latest_aggregate_traffic_sample_before(db: Session, before: datetime) -> TrafficSample | None:
    return db.scalars(
        select(TrafficSample)
        .where(TrafficSample.user_id.is_(None), TrafficSample.captured_at < before)
        .order_by(TrafficSample.captured_at.desc())
        .limit(1)
    ).first()


def traffic_delta_since_baseline(
    current: tuple[int, int, int],
    baseline: tuple[int, int, int] | None,
) -> TrafficPeriodSummary:
    if baseline is None:
        return TrafficPeriodSummary(
            traffic_in_bytes=current[0],
            traffic_out_bytes=current[1],
            traffic_bytes=current[2],
        )
    return TrafficPeriodSummary(
        traffic_in_bytes=max(0, current[0] - baseline[0]),
        traffic_out_bytes=max(0, current[1] - baseline[1]),
        traffic_bytes=max(0, current[2] - baseline[2]),
    )


def earliest_server_first_connection(db: Session) -> datetime | None:
    """Самое раннее подключение любого пользователя к прокси (серверу)."""
    first_user = db.scalar(
        select(func.min(ProxyUser.first_connection_at)).where(ProxyUser.first_connection_at.isnot(None))
    )
    if first_user is not None:
        return first_user
    first_event = db.scalar(select(func.min(TrafficEvent.logged_at)).where(TrafficEvent.logged_at.isnot(None)))
    if first_event is not None:
        return first_event
    return db.scalar(
        select(func.min(ProxyUser.created_at)).where(
            or_(ProxyUser.traffic_bytes > 0, ProxyUser.requests_count > 0)
        )
    )


def build_traffic_summary(
    db: Session, now: datetime | None = None, *, username_prefix: str | None = None
) -> TrafficSummaryOut:
    now = now or datetime.now(timezone.utc)
    month_start, month_end_exclusive, month_label = calendar_month_bounds_utc(now)
    current = aggregate_users_traffic_totals(db, username_prefix=username_prefix)
    first_connection_at = earliest_server_first_connection(db)
    all_time = TrafficPeriodSummary(
        traffic_in_bytes=current[0],
        traffic_out_bytes=current[1],
        traffic_bytes=current[2],
    )
    # Per-prefix operators only see live user totals (no global aggregate samples).
    if username_prefix:
        month = all_time
    else:
        baseline_row = latest_aggregate_traffic_sample_before(db, month_start)
        baseline = None
        if baseline_row is not None:
            baseline = (
                baseline_row.traffic_in_bytes,
                baseline_row.traffic_out_bytes,
                baseline_row.traffic_bytes,
            )
        else:
            first_in_month = db.scalars(
                select(TrafficSample)
                .where(
                    TrafficSample.user_id.is_(None),
                    TrafficSample.captured_at >= month_start,
                    TrafficSample.captured_at < month_end_exclusive,
                )
                .order_by(TrafficSample.captured_at.asc())
                .limit(1)
            ).first()
            if first_in_month is not None:
                baseline = (
                    first_in_month.traffic_in_bytes,
                    first_in_month.traffic_out_bytes,
                    first_in_month.traffic_bytes,
                )
        if baseline is not None:
            month = traffic_delta_since_baseline(current, baseline)
        else:
            month = all_time
    month_end = month_end_exclusive - timedelta(microseconds=1)
    return TrafficSummaryOut(
        all_time=all_time,
        month=month,
        month_label=month_label,
        month_start=month_start,
        month_end=month_end,
        first_connection_at=first_connection_at,
    )


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        columns = [row[1] for row in conn.execute(text("PRAGMA table_info(proxy_users)")).fetchall()]
        if "traffic_in_bytes" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN traffic_in_bytes INTEGER DEFAULT 0"))
        if "traffic_out_bytes" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN traffic_out_bytes INTEGER DEFAULT 0"))
        if "allow_mtproto" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN allow_mtproto BOOLEAN DEFAULT 0"))
        if "mtproto_secret" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN mtproto_secret TEXT"))
        if "mtproto_ad_enabled" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN mtproto_ad_enabled BOOLEAN DEFAULT 0"))
        if "mtproto_ad_channel" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN mtproto_ad_channel TEXT"))
        if "mtproto_ad_tag" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN mtproto_ad_tag TEXT"))
        if "allow_web" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN allow_web BOOLEAN DEFAULT 0"))
            # Одноразово: всем, у кого включён MTProto, включаем и Telegram WEB-прокси.
            conn.execute(
                text(
                    "UPDATE proxy_users SET allow_web = 1 "
                    "WHERE allow_mtproto = 1 AND TRIM(COALESCE(mtproto_secret, '')) != ''"
                )
            )
        conn.execute(
            text(
                "UPDATE proxy_users "
                "SET traffic_out_bytes = traffic_bytes "
                "WHERE traffic_bytes > 0 AND traffic_in_bytes = 0 AND traffic_out_bytes = 0"
            )
        )
        traffic_state_columns = [row[1] for row in conn.execute(text("PRAGMA table_info(traffic_state)")).fetchall()]
        if "last_sample_ts" not in traffic_state_columns:
            conn.execute(text("ALTER TABLE traffic_state ADD COLUMN last_sample_ts INTEGER DEFAULT 0"))
        if "expires_at" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN expires_at TIMESTAMP"))
        if "traffic_limit_bytes" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN traffic_limit_bytes INTEGER"))
        if "first_connection_at" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN first_connection_at TIMESTAMP"))
            conn.execute(
                text(
                    """
                    UPDATE proxy_users
                    SET first_connection_at = (
                        SELECT MIN(te.logged_at)
                        FROM traffic_events te
                        WHERE te.username = proxy_users.username AND te.logged_at IS NOT NULL
                    )
                    WHERE (traffic_bytes > 0 OR requests_count > 0)
                      AND first_connection_at IS NULL
                    """
                )
            )
            conn.execute(
                text(
                    """
                    UPDATE proxy_users
                    SET first_connection_at = created_at
                    WHERE (traffic_bytes > 0 OR requests_count > 0)
                      AND first_connection_at IS NULL
                    """
                )
            )
        if "last_online_at" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN last_online_at TIMESTAMP"))
            conn.execute(
                text(
                    """
                    UPDATE proxy_users
                    SET last_online_at = (
                        SELECT MAX(te.logged_at)
                        FROM traffic_events te
                        WHERE te.username = proxy_users.username AND te.logged_at IS NOT NULL
                    )
                    WHERE last_online_at IS NULL
                    """
                )
            )
        if "online_window_started_at" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN online_window_started_at TIMESTAMP"))
            conn.execute(
                text(
                    """
                    UPDATE proxy_users
                    SET online_window_started_at = last_online_at
                    WHERE online_window_started_at IS NULL AND last_online_at IS NOT NULL
                    """
                )
            )
        if "connections_http" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN connections_http INTEGER DEFAULT 0"))
        if "connections_http_ips" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN connections_http_ips INTEGER DEFAULT 0"))
        if "connections_socks5" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN connections_socks5 INTEGER DEFAULT 0"))
        if "connections_socks5_ips" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN connections_socks5_ips INTEGER DEFAULT 0"))
        if "connections_mtproto" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN connections_mtproto INTEGER DEFAULT 0"))
        if "connections_mtproto_ips" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN connections_mtproto_ips INTEGER DEFAULT 0"))
        if "session_limit_per_protocol" not in columns:
            conn.execute(text("ALTER TABLE proxy_users ADD COLUMN session_limit_per_protocol INTEGER DEFAULT 5"))
        conn.execute(
            text(
                "UPDATE proxy_users "
                "SET session_limit_per_protocol = 5 "
                "WHERE session_limit_per_protocol IS NULL OR session_limit_per_protocol < 1"
            )
        )
        session_columns = [row[1] for row in conn.execute(text("PRAGMA table_info(proxy_active_sessions)")).fetchall()]
        if session_columns and "client_ip" not in session_columns:
            conn.execute(text("ALTER TABLE proxy_active_sessions ADD COLUMN client_ip TEXT DEFAULT ''"))
        panel_columns = [row[1] for row in conn.execute(text("PRAGMA table_info(panel_settings)")).fetchall()]
        if panel_columns and "vless_singbox_restart_pending" not in panel_columns:
            conn.execute(
                text("ALTER TABLE panel_settings ADD COLUMN vless_singbox_restart_pending BOOLEAN DEFAULT 0")
            )
            conn.execute(
                text(
                    "UPDATE panel_settings SET vless_singbox_restart_pending = 1 "
                    "WHERE vless_enabled = 1 AND TRIM(COALESCE(vless_link, '')) != ''"
                )
            )
        if panel_columns and "telegram_backup_enabled" not in panel_columns:
            conn.execute(text("ALTER TABLE panel_settings ADD COLUMN telegram_backup_enabled BOOLEAN DEFAULT 0"))
        if panel_columns and "telegram_backup_schedule" not in panel_columns:
            conn.execute(
                text(
                    "ALTER TABLE panel_settings ADD COLUMN telegram_backup_schedule "
                    "VARCHAR(128) DEFAULT '09:00,20:00'"
                )
            )
        if panel_columns and "telegram_backup_retention_days" not in panel_columns:
            conn.execute(
                text("ALTER TABLE panel_settings ADD COLUMN telegram_backup_retention_days INTEGER DEFAULT 7")
            )
        if panel_columns and "telegram_backup_last_slot" not in panel_columns:
            conn.execute(text("ALTER TABLE panel_settings ADD COLUMN telegram_backup_last_slot VARCHAR(32)"))
        if panel_columns and "vless_source" not in panel_columns:
            conn.execute(
                text("ALTER TABLE panel_settings ADD COLUMN vless_source VARCHAR(32) DEFAULT 'link'")
            )
        if panel_columns and "vless_subscription_url" not in panel_columns:
            conn.execute(text("ALTER TABLE panel_settings ADD COLUMN vless_subscription_url TEXT"))
        if panel_columns and "vless_subscription_cache" not in panel_columns:
            conn.execute(text("ALTER TABLE panel_settings ADD COLUMN vless_subscription_cache TEXT"))
        if panel_columns and "vless_subscription_updated_at" not in panel_columns:
            conn.execute(
                text("ALTER TABLE panel_settings ADD COLUMN vless_subscription_updated_at TIMESTAMP")
            )
        if panel_columns and "vless_subscription_last_status" not in panel_columns:
            conn.execute(
                text("ALTER TABLE panel_settings ADD COLUMN vless_subscription_last_status VARCHAR(512)")
            )
        if panel_columns and "vless_subscription_node_count" not in panel_columns:
            conn.execute(
                text("ALTER TABLE panel_settings ADD COLUMN vless_subscription_node_count INTEGER DEFAULT 0")
            )
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    TELEGRAM_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    with SessionLocal() as session:
        state = session.get(TrafficState, 1)
        if state is None:
            session.add(TrafficState(id=1, file_offset=0))
            session.commit()
        ps = session.get(PanelSettings, 1)
        if ps is None:
            session.add(
                PanelSettings(
                    id=1,
                    vless_enabled=False,
                    vless_link=None,
                    vless_source="link",
                    vless_subscription_url=None,
                    vless_subscription_cache=None,
                    vless_subscription_updated_at=None,
                    vless_subscription_last_status=None,
                    vless_subscription_node_count=0,
                    vless_singbox_restart_pending=False,
                )
            )
            session.commit()


def _sqlite_database_path() -> Path | None:
    if not DATABASE_URL.startswith("sqlite"):
        return None
    u = make_url(DATABASE_URL)
    if not u.database:
        return None
    return Path(u.database)


def _sqlite_backup_file(dest_path: Path) -> None:
    src_path = _sqlite_database_path()
    if src_path is None:
        raise RuntimeError("SQLite URL required")
    src_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(src_path))
    try:
        dst_conn = sqlite3.connect(str(dest_path))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def maybe_prune_traffic_events(session: Session) -> bool:
    deleted_any = False
    if not TRAFFIC_EVENTS_ENABLED:
        cnt = int(session.scalar(select(func.count()).select_from(TrafficEvent)) or 0)
        if cnt > 0:
            session.execute(delete(TrafficEvent))
            deleted_any = True
        return deleted_any
    if TRAFFIC_EVENTS_RETENTION_HOURS > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=TRAFFIC_EVENTS_RETENTION_HOURS)
        res = session.execute(
            text("DELETE FROM traffic_events WHERE logged_at IS NOT NULL AND logged_at < :cutoff"),
            {"cutoff": cutoff},
        )
        if (res.rowcount or 0) > 0:
            deleted_any = True
    cnt = session.scalar(select(func.count()).select_from(TrafficEvent))
    if cnt is None or cnt <= PRUNE_TRAFFIC_EVENTS_MAX_ROWS:
        return deleted_any
    res = session.execute(
        text(
            "DELETE FROM traffic_events WHERE id IN "
            "(SELECT id FROM traffic_events ORDER BY id ASC LIMIT :lim)"
        ),
        {"lim": PRUNE_TRAFFIC_EVENTS_CHUNK},
    )
    if (res.rowcount or 0) > 0:
        deleted_any = True
    return deleted_any


def maybe_prune_traffic_samples(session: Session) -> bool:
    """Удаляет старые строки traffic_samples (графики в API — до 24 ч)."""
    if TRAFFIC_SAMPLES_RETENTION_HOURS <= 0:
        return False
    deleted_any = False
    cutoff = datetime.now(timezone.utc) - timedelta(hours=TRAFFIC_SAMPLES_RETENTION_HOURS)
    for _ in range(max(1, TRAFFIC_SAMPLES_PRUNE_MAX_BATCHES)):
        res = session.execute(
            text(
                "DELETE FROM traffic_samples WHERE id IN ("
                "SELECT id FROM traffic_samples WHERE captured_at < :cutoff "
                "ORDER BY id ASC LIMIT :lim)"
            ),
            {"cutoff": cutoff, "lim": TRAFFIC_SAMPLES_PRUNE_CHUNK},
        )
        deleted = res.rowcount or 0
        if deleted > 0:
            deleted_any = True
        if deleted < TRAFFIC_SAMPLES_PRUNE_CHUNK:
            break
    return deleted_any


def maybe_sqlite_vacuum_if_needed(*, force: bool = False) -> None:
    global _vacuum_last_ts
    if not DATABASE_URL.startswith("sqlite"):
        return
    now = time.time()
    if not force and now - _vacuum_last_ts < SQLITE_VACUUM_INTERVAL_SECONDS:
        return
    path = _sqlite_database_path()
    if path is None:
        return
    try:
        con = sqlite3.connect(str(path))
        try:
            con.execute("VACUUM")
        finally:
            con.close()
        _vacuum_last_ts = now
        logging.getLogger("proxy.panel").info("SQLite VACUUM completed")
    except Exception as exc:
        logging.getLogger("proxy.panel").warning("SQLite VACUUM failed: %s", exc)


def run_startup_db_maintenance() -> None:
    """One-time prune + optional purge of per-user samples after config change."""
    with SessionLocal() as session:
        if not TRAFFIC_SAMPLES_PER_USER:
            session.execute(text("DELETE FROM traffic_samples WHERE user_id IS NOT NULL"))
        maybe_prune_traffic_events(session)
        maybe_prune_traffic_samples(session)
        session.commit()
    maybe_sqlite_vacuum_if_needed(force=True)


def get_db():
    with SessionLocal() as session:
        yield session


def get_panel_settings(session: Session) -> PanelSettings:
    s = session.get(PanelSettings, 1)
    if s is None:
        s = PanelSettings(
            id=1,
            vless_enabled=False,
            vless_link=None,
            vless_source="link",
            vless_subscription_url=None,
            vless_subscription_cache=None,
            vless_subscription_updated_at=None,
            vless_subscription_last_status=None,
            vless_subscription_node_count=0,
            vless_singbox_restart_pending=False,
            telegram_backup_enabled=False,
            telegram_backup_schedule="09:00,20:00",
            telegram_backup_retention_days=7,
            telegram_backup_last_slot=None,
        )
        session.add(s)
        session.commit()
        session.refresh(s)
    return s



def _normalize_vless_source(raw: str | None) -> str:
    s = (raw or "link").strip().lower()
    return "subscription" if s in ("subscription", "sub", "url") else "link"


def redact_subscription_url(url: str | None) -> str:
    """Для логов/статуса: host + укороченный path без токена."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        u = urlparse(raw)
        host = u.hostname or ""
        path = u.path or ""
        if len(path) > 24:
            path = path[:12] + "…" + path[-6:]
        return f"{u.scheme}://{host}{path}"
    except Exception:
        return "(subscription-url)"


def vless_nodes_from_settings(settings: PanelSettings) -> list[dict]:
    source = _normalize_vless_source(getattr(settings, "vless_source", None))
    if source == "subscription":
        return load_nodes_cache(getattr(settings, "vless_subscription_cache", None))
    link = (settings.vless_link or "").strip()
    if not link:
        return []
    return [parse_vless_url(link)]


def _vless_settings_out(s: PanelSettings) -> VlessSettingsOut:
    return VlessSettingsOut(
        vless_enabled=s.vless_enabled,
        vless_link=s.vless_link,
        vless_source=_normalize_vless_source(getattr(s, "vless_source", None)),
        vless_subscription_url=getattr(s, "vless_subscription_url", None),
        vless_subscription_updated_at=getattr(s, "vless_subscription_updated_at", None),
        vless_subscription_last_status=getattr(s, "vless_subscription_last_status", None),
        vless_subscription_node_count=int(getattr(s, "vless_subscription_node_count", 0) or 0),
        vless_active=vless_upstream_active(s),
        vless_clients_chained=vless_clients_chained(s),
        vless_singbox_restart_pending=bool(s.vless_singbox_restart_pending),
    )


def vless_upstream_active(settings: PanelSettings) -> bool:
    if not settings.vless_enabled:
        return False
    try:
        nodes = vless_nodes_from_settings(settings)
        if not nodes:
            return False
        build_singbox_config_nodes(nodes, enabled=True)
        return True
    except ValueError:
        return False


def _socks5_drain_connect_reply(sock: socket.socket) -> bool:
    """Читает ответ SOCKS5 CONNECT; True если REP=0 (успех)."""
    head = sock.recv(4)
    if len(head) < 4 or head[0] != 0x05:
        return False
    rep = head[1]
    atyp = head[3]
    rest = 0
    if atyp == 0x01:
        rest = 4 + 2
    elif atyp == 0x03:
        ln_b = sock.recv(1)
        if len(ln_b) != 1:
            return False
        rest = ln_b[0] + 2
    elif atyp == 0x04:
        rest = 16 + 2
    else:
        return False
    body = sock.recv(rest) if rest else b""
    if len(body) != rest:
        return False
    return rep == 0x00


def probe_singbox_vless_path_ok() -> bool:
    """
    Проверяет: sing-box слушает SOCKS и даёт установить исходящее TCP через VLESS.
    Если VLESS до апстрима мёртв, REP будет не 0 — не включаем parent в 3proxy.
    """
    if VLESS_CHAIN_PROBE_TIMEOUT <= 0:
        return False
    host = VLESS_CHAIN_PROBE_HOST
    port = VLESS_CHAIN_PROBE_PORT
    probe_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    try:
        probe_ip = ipaddress.ip_address(host)
    except ValueError:
        probe_ip = None
        raw = host.encode("utf-8")
        if len(raw) < 1 or len(raw) > 255:
            return False
    sock: socket.socket | None = None
    try:
        sock = socket.create_connection(
            (SINGBOX_SOCKS_HOST, SINGBOX_SOCKS_PORT),
            timeout=VLESS_CHAIN_PROBE_TIMEOUT,
        )
        sock.settimeout(VLESS_CHAIN_PROBE_TIMEOUT)
        sock.sendall(b"\x05\x01\x00")
        meth = sock.recv(2)
        if meth != b"\x05\x00":
            return False
        if probe_ip is not None:
            if probe_ip.version == 4:
                req = b"\x05\x01\x00\x01" + probe_ip.packed + port.to_bytes(2, "big")
            else:
                req = b"\x05\x01\x00\x04" + probe_ip.packed + port.to_bytes(2, "big")
        else:
            req = b"\x05\x01\x00\x03" + bytes([len(raw)]) + raw + port.to_bytes(2, "big")
        sock.sendall(req)
        return _socks5_drain_connect_reply(sock)
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def singbox_disk_has_vless_outbound() -> bool:
    """На общем томе должен лежать JSON с outbound vless-out (не только direct в памяти процесса)."""
    try:
        raw = SINGBOX_CONFIG_PATH.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return False
    for ob in data.get("outbounds") or []:
        if not isinstance(ob, dict):
            continue
        if ob.get("tag") != "vless-out":
            continue
        if ob.get("type") in ("vless", "urltest"):
            return True
    return False


def vless_proxy_chain_active(settings: PanelSettings) -> bool:
    """Технически включаем parent в 3proxy/mtg: ссылка OK, JSON с vless-out на диске, прога через sing-box."""
    if not vless_upstream_active(settings):
        return False
    if not singbox_disk_has_vless_outbound():
        return False
    return probe_singbox_vless_path_ok()


def vless_clients_chained(settings: PanelSettings) -> bool:
    """Для UI «всё зелёное»: то же + подтверждён рестарт sing-box после смены ссылки."""
    if not vless_proxy_chain_active(settings):
        return False
    return not settings.vless_singbox_restart_pending


def _docker_http_request(method: str, path: str, body: bytes = b"", timeout: float = 10.0) -> tuple[int, bytes]:
    """
    Минимальный HTTP-клиент к Docker Engine API через unix-socket.
    Нужен для авто-рестарта сервисов после обновления VLESS.
    """
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(DOCKER_SOCKET_PATH)
        headers = [
            f"{method} {path} HTTP/1.1",
            "Host: docker",
            "Connection: close",
            f"Content-Length: {len(body)}",
        ]
        if body:
            headers.append("Content-Type: application/json")
        headers.extend(["", ""])
        req = "\r\n".join(headers).encode("utf-8") + body
        sock.sendall(req)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
        raw = b"".join(chunks)
    finally:
        try:
            sock.close()
        except OSError:
            pass
    if not raw:
        return 0, b""
    head, _, payload = raw.partition(b"\r\n\r\n")
    head_lines = head.split(b"\r\n")
    first_line = head_lines[0].decode("utf-8", errors="replace") if head_lines else ""
    parts = first_line.split(" ")
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    # Docker API часто отвечает chunked transfer.
    is_chunked = False
    for ln in head_lines[1:]:
        if b":" not in ln:
            continue
        k, v = ln.split(b":", 1)
        if k.strip().lower() == b"transfer-encoding" and b"chunked" in v.strip().lower():
            is_chunked = True
            break
    if is_chunked:
        decoded = bytearray()
        rest = payload
        while rest:
            line, sep, tail = rest.partition(b"\r\n")
            if not sep:
                break
            try:
                size = int(line.strip().split(b";", 1)[0], 16)
            except ValueError:
                break
            if size == 0:
                break
            if len(tail) < size + 2:
                break
            decoded.extend(tail[:size])
            rest = tail[size + 2 :]
        payload = bytes(decoded)
    return status, payload


def _docker_container_ids_by_service(service_name: str) -> list[str]:
    filters = json.dumps({"label": [f"com.docker.compose.service={service_name}"]}, separators=(",", ":"))
    status, payload = _docker_http_request(
        "GET",
        f"/containers/json?all=1&filters={quote(filters, safe='')}",
    )
    if status != 200:
        return []
    try:
        items = json.loads(payload.decode("utf-8") or "[]")
    except json.JSONDecodeError:
        return []
    out: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        cid = item.get("Id")
        if isinstance(cid, str) and cid:
            out.append(cid)
    return out


def restart_vless_runtime_services() -> tuple[bool, str]:
    """
    Перезапускает sing-box/proxy/mtproto после изменения VLESS-ссылки.
    Возвращает (ok, message), чтобы UI показывал понятный статус.
    """
    if not AUTO_RESTART_VLESS_SERVICES:
        return True, "auto-restart disabled"
    if not Path(DOCKER_SOCKET_PATH).exists():
        return False, f"Docker socket not found: {DOCKER_SOCKET_PATH}"

    restarted = 0
    for service in VLESS_RESTART_SERVICES:
        ids = _docker_container_ids_by_service(service)
        if not ids:
            # Не считаем это фатальной ошибкой: состав стека может отличаться.
            continue
        for cid in ids:
            status, _ = _docker_http_request("POST", f"/containers/{cid}/restart?t=12", timeout=20.0)
            if status not in (204, 304):
                return False, f"restart failed for service={service}, status={status}"
            restarted += 1

    if restarted == 0:
        return False, "no compose service containers found for restart"

    # Небольшая пауза: после restart сразу идёт синхронизация конфигов/проба.
    time.sleep(1.5)
    return True, "ok"


def as_utc(dt: datetime | None) -> datetime | None:
    """Normalize DB/log datetimes for safe comparison (SQLite often returns naive UTC)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def as_utc_naive(dt: datetime) -> datetime:
    """Store UTC without tzinfo — matches how other panel timestamps are persisted."""
    return as_utc(dt).replace(tzinfo=None)  # type: ignore[union-attr]


def maybe_mark_first_connection(user: ProxyUser, when: datetime | None = None) -> None:
    if user.first_connection_at is not None:
        return
    user.first_connection_at = as_utc_naive(when or datetime.now(timezone.utc))


def mark_user_online_activity(user: ProxyUser, when: datetime | None = None) -> None:
    ts = when or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    prev_last = user.last_online_at
    if prev_last is not None and prev_last.tzinfo is None:
        prev_last = prev_last.replace(tzinfo=timezone.utc)

    if prev_last is None:
        user.online_window_started_at = ts.replace(tzinfo=None)
    else:
        if ts - prev_last > timedelta(seconds=max(1, ONLINE_LOOKBACK_SECONDS)):
            user.online_window_started_at = ts.replace(tzinfo=None)
        elif user.online_window_started_at is None:
            user.online_window_started_at = prev_last.replace(tzinfo=None)

    last = user.last_online_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if last is None or ts > last:
        user.last_online_at = ts.replace(tzinfo=None)
    maybe_mark_first_connection(user, ts)


def user_is_online(user: ProxyUser, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if user.last_online_at is None:
        return False
    if user.online_window_started_at is None:
        return False
    last = user.last_online_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    started = user.online_window_started_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return (
        last >= now - timedelta(seconds=max(1, ONLINE_LOOKBACK_SECONDS))
        and (last - started) >= timedelta(seconds=max(1, ONLINE_MIN_SPAN_SECONDS))
    )


def user_is_idle(user: ProxyUser, now: datetime | None = None, *, is_online: bool | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    online_flag = user_is_online(user, now) if is_online is None else bool(is_online)
    if online_flag:
        return False
    if user.last_online_at is None:
        return False
    last = user.last_online_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return last >= now - timedelta(seconds=max(1, ONLINE_LOOKBACK_SECONDS))


def user_has_proxy_access(user: ProxyUser, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if user.expires_at is not None:
        exp = user.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= now:
            return False
    if user.traffic_limit_bytes is not None:
        if user.traffic_limit_bytes <= 0:
            return False
        if user.traffic_bytes >= user.traffic_limit_bytes:
            return False
    return True


USER_LIST_SORT_FIELDS = frozenset(
    {
        "id",
        "username",
        "allow_http",
        "allow_mtproto",
        "allow_web",
        "traffic_in_bytes",
        "traffic_out_bytes",
        "traffic_bytes",
        "requests_count",
        "connections_http",
        "connections_mtproto",
        "connections_total",
        "is_online",
        "last_online_at",
        "expires_at",
        "traffic_limit_bytes",
        "access_allowed",
    }
)

CONNECTION_LIST_SORT_FIELDS = frozenset(
    {
        "id",
        "username",
        "connections_http",
        "connections_mtproto",
        "connections_total",
        "is_online",
    }
)


def user_access_allowed_sort_expr(now: datetime | None = None):
    """SQL: 1 — доступ разрешён, 0 — заблокирован (для ORDER BY)."""
    now = now or datetime.now(timezone.utc)
    expiry_ok = or_(ProxyUser.expires_at.is_(None), ProxyUser.expires_at > now)
    limit_ok = or_(
        ProxyUser.traffic_limit_bytes.is_(None),
        and_(ProxyUser.traffic_limit_bytes > 0, ProxyUser.traffic_bytes < ProxyUser.traffic_limit_bytes),
    )
    return case((and_(expiry_ok, limit_ok), 1), else_=0)


def online_activity_cutoff(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now - timedelta(seconds=max(1, ONLINE_LOOKBACK_SECONDS))


def online_activity_span_seconds_expr():
    return (func.julianday(ProxyUser.last_online_at) - func.julianday(ProxyUser.online_window_started_at)) * 86400.0


def fetch_online_usernames(db: Session, now: datetime | None = None) -> set[str]:
    cutoff = online_activity_cutoff(now)
    span_expr = online_activity_span_seconds_expr()
    rows = db.execute(
        select(ProxyUser.username).where(
            ProxyUser.last_online_at.isnot(None),
            ProxyUser.online_window_started_at.isnot(None),
            ProxyUser.last_online_at >= cutoff,
            span_expr >= max(1, ONLINE_MIN_SPAN_SECONDS),
        )
    ).all()
    return {str(username) for username, in rows if isinstance(username, str) and username}


def user_online_sort_expr(now: datetime | None = None):
    cutoff = online_activity_cutoff(now)
    span_expr = online_activity_span_seconds_expr()
    return case(
        (
            and_(
                ProxyUser.last_online_at.isnot(None),
                ProxyUser.online_window_started_at.isnot(None),
                ProxyUser.last_online_at >= cutoff,
                span_expr >= max(1, ONLINE_MIN_SPAN_SECONDS),
            ),
            1,
        ),
        else_=0,
    )


def users_list_order_clauses(sort_by: str, sort_dir: str, *, now: datetime | None = None):
    field = sort_by if sort_by in USER_LIST_SORT_FIELDS else "id"
    descending = sort_dir.lower() == "desc"
    columns = {
        "id": ProxyUser.id,
        "username": ProxyUser.username,
        "allow_http": ProxyUser.allow_http,
        "allow_mtproto": ProxyUser.allow_mtproto,
        "allow_web": ProxyUser.allow_web,
        "traffic_in_bytes": ProxyUser.traffic_in_bytes,
        "traffic_out_bytes": ProxyUser.traffic_out_bytes,
        "traffic_bytes": ProxyUser.traffic_bytes,
        "requests_count": ProxyUser.requests_count,
        "connections_http": ProxyUser.connections_http,
        "connections_mtproto": ProxyUser.connections_mtproto,
        "connections_total": (ProxyUser.connections_http + ProxyUser.connections_mtproto),
        "is_online": user_online_sort_expr(now),
        "last_online_at": ProxyUser.last_online_at,
        "expires_at": ProxyUser.expires_at,
        "traffic_limit_bytes": ProxyUser.traffic_limit_bytes,
        "access_allowed": user_access_allowed_sort_expr(now),
    }
    column = columns[field]
    primary = column.desc() if descending else column.asc()
    clauses = [primary]
    if field != "id":
        clauses.append(ProxyUser.id.asc())
    return clauses


def connections_list_order_clauses(sort_by: str, sort_dir: str, *, now: datetime | None = None):
    field = sort_by if sort_by in CONNECTION_LIST_SORT_FIELDS else "connections_total"
    descending = sort_dir.lower() == "desc"
    columns = {
        "id": ProxyUser.id,
        "username": ProxyUser.username,
        "connections_http": ProxyUser.connections_http,
        "connections_mtproto": ProxyUser.connections_mtproto,
        "connections_total": (ProxyUser.connections_http + ProxyUser.connections_mtproto),
        "is_online": user_online_sort_expr(now),
    }
    column = columns[field]
    primary = column.desc() if descending else column.asc()
    clauses = [primary]
    if field != "id":
        clauses.append(ProxyUser.id.asc())
    return clauses


def aggregate_connection_totals(
    db: Session, *, username_prefix: str | None = None
) -> ConnectionTotalsOut:
    stmt = select(
        func.coalesce(func.sum(ProxyUser.connections_http), 0),
        func.coalesce(func.sum(ProxyUser.connections_http_ips), 0),
        func.coalesce(func.sum(ProxyUser.connections_mtproto), 0),
        func.coalesce(func.sum(ProxyUser.connections_mtproto_ips), 0),
    )
    if username_prefix:
        stmt = stmt.where(_username_prefix_filter(username_prefix))
    row = db.execute(stmt).one()
    http_total = int(row[0])
    http_ips = int(row[1])
    mtproto_total = int(row[2])
    mtproto_ips = int(row[3])
    all_total = http_total + mtproto_total
    all_ips = http_ips + mtproto_ips
    users_stmt = select(func.count()).select_from(ProxyUser).where(
        (ProxyUser.connections_http + ProxyUser.connections_mtproto) > 0
    )
    if username_prefix:
        users_stmt = users_stmt.where(_username_prefix_filter(username_prefix))
    users_with_connections = int(db.scalar(users_stmt) or 0)
    return ConnectionTotalsOut(
        connections_http=http_total,
        connections_http_ips=http_ips,
        connections_mtproto=mtproto_total,
        connections_mtproto_ips=mtproto_ips,
        connections_total=all_total,
        connections_total_ips=all_ips,
        users_with_connections=users_with_connections,
    )


def connection_user_to_out(user: ProxyUser, *, now: datetime | None = None, is_online: bool | None = None) -> ConnectionUserOut:
    now = now or datetime.now(timezone.utc)
    online_value = user_is_online(user, now) if is_online is None else bool(is_online)
    total_ips = user.connections_http_ips + user.connections_mtproto_ips
    return ConnectionUserOut(
        id=user.id,
        username=user.username,
        allow_http=user.allow_http,
        allow_mtproto=user.allow_mtproto,
        allow_web=bool(getattr(user, "allow_web", False)),
        connections_http=user.connections_http,
        connections_http_ips=user.connections_http_ips,
        connections_mtproto=user.connections_mtproto,
        connections_mtproto_ips=user.connections_mtproto_ips,
        connections_total=user.connections_http + user.connections_mtproto,
        connections_total_ips=total_ips,
        is_online=online_value,
    )


def user_to_out(
    user: ProxyUser,
    *,
    now: datetime | None = None,
    is_online: bool | None = None,
) -> UserOut:
    now = now or datetime.now(timezone.utc)
    online_value = user_is_online(user, now) if is_online is None else bool(is_online)
    idle_value = user_is_idle(user, now, is_online=online_value)
    return UserOut(
        id=user.id,
        username=user.username,
        password=user.password,
        allow_http=user.allow_http,
        allow_mtproto=user.allow_mtproto,
        allow_web=bool(getattr(user, "allow_web", False)),
        mtproto_secret=user.mtproto_secret,
        mtproto_ad_enabled=bool(user.mtproto_ad_enabled),
        mtproto_ad_channel=user.mtproto_ad_channel,
        mtproto_ad_tag=user.mtproto_ad_tag,
        traffic_in_bytes=user.traffic_in_bytes,
        traffic_out_bytes=user.traffic_out_bytes,
        traffic_bytes=user.traffic_bytes,
        requests_count=user.requests_count,
        connections_http=user.connections_http,
        connections_http_ips=user.connections_http_ips,
        connections_mtproto=user.connections_mtproto,
        connections_mtproto_ips=user.connections_mtproto_ips,
        connections_total=user.connections_http + user.connections_mtproto,
        connections_total_ips=user.connections_http_ips + user.connections_mtproto_ips,
        first_connection_at=user.first_connection_at,
        last_online_at=user.last_online_at,
        created_at=user.created_at,
        expires_at=user.expires_at,
        traffic_limit_bytes=user.traffic_limit_bytes,
        access_allowed=user_has_proxy_access(user, now),
        is_online=online_value,
        is_idle=idle_value,
    )


def escape_3proxy_token(value: str) -> str:
    """
    Escape special characters so credentials are parsed correctly by 3proxy.
    """
    escaped = value.replace("\\", "\\\\")
    escaped = escaped.replace("$", "\\$")
    escaped = escaped.replace('"', '\\"')
    escaped = escaped.replace(" ", "\\ ")
    return escaped


def quote_3proxy_password(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f"\"{escaped}\""


def render_proxy_config(
    users: list[ProxyUser], settings: PanelSettings, *, apply_upstream_chain: bool
) -> str:
    users_line = []
    http_users = []
    now = datetime.now(timezone.utc)

    for user in users:
        users_line.append(f"{escape_3proxy_token(user.username)}:CL:{quote_3proxy_password(user.password)}")
        if user.allow_http and user_has_proxy_access(user, now):
            http_users.append(user.username)

    if not users_line:
        users_line.append("disabled_user:CL:disabled_password")

    http_acl = ",".join(http_users) if http_users else "__none__"

    # В 3proxy «parent» обязан идти сразу после «allow» (иначе Chaining error / цепочка не работает).
    if apply_upstream_chain:
        http_block = f"""flush
allow {http_acl}
parent 1000 socks5+ {SINGBOX_SOCKS_HOST} {SINGBOX_SOCKS_PORT}
proxy -p3128 -a
"""
    else:
        http_block = f"""flush
allow {http_acl}
proxy -p3128 -a
"""

    # Log format: YYMMDDHHMMSS|username|bytes_in|bytes_out|service|client_ip|client_port
    # Leading "G" is 3proxy log-type char (same as stock default format): without it,
    # %y/%m/%T/%. are emitted as literals instead of date/time values.
    return f"""monitor /etc/3proxy/3proxy.cfg
log /var/log/3proxy/traffic.log
logformat "G%y%m%d%H%M%S|%U|%I|%O|%N|%C|%c"
# Emit intermediate records for long-lived connections,
# so panel counters update before the connection is closed.
logdump {PROXY_LOGDUMP_BYTES} {PROXY_LOGDUMP_BYTES}
rotate 7
nserver 1.1.1.1
nserver 8.8.8.8
nscache 65536
auth strong
users {" ".join(users_line)}
{http_block}
flush
deny *
"""


def generate_proxy_user_password() -> str:
    # 3proxy log format: username|... must not contain ':' or '|' in password
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(20))


def normalize_mtproto_ad_channel(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise ValueError("mtproto_ad_channel is required when advertising is enabled")
    if value.startswith("@"):
        value = f"https://t.me/{value[1:]}"
    elif value.startswith("t.me/"):
        value = f"https://{value}"
    elif not value.startswith(("http://", "https://")):
        raise ValueError("mtproto_ad_channel must be a public t.me link or @username")
    parsed = urlparse(value)
    host = (parsed.netloc or "").lower()
    if host not in ("t.me", "telegram.me", "www.t.me"):
        raise ValueError("mtproto_ad_channel must point to t.me or telegram.me")
    path = (parsed.path or "").strip("/")
    if not path or path.startswith("+"):
        raise ValueError("use a public channel/group link (not a private invite)")
    return value


def normalize_mtproto_ad_tag(raw: str) -> str:
    value = raw.strip().lower()
    if not _MTPROTO_AD_TAG_RE.fullmatch(value):
        raise ValueError("mtproto_ad_tag must be exactly 32 hexadecimal characters (from @MTProxybot)")
    return value


def validate_mtproto_ad_settings(
    *,
    allow_mtproto: bool,
    ad_enabled: bool,
    ad_channel: str | None,
    ad_tag: str | None,
) -> tuple[bool, str | None, str | None]:
    if not ad_enabled:
        return False, None, None
    if not allow_mtproto:
        raise ValueError("MTProto must be enabled to use sponsored channel advertising")
    if not ad_channel or not ad_channel.strip():
        raise ValueError("mtproto_ad_channel is required when advertising is enabled")
    channel = normalize_mtproto_ad_channel(ad_channel)
    tag: str | None = None
    if ad_tag and ad_tag.strip():
        tag = normalize_mtproto_ad_tag(ad_tag)
    return True, channel, tag


def mtproto_secret_to_telemt_user_secret(mtproto_secret: str) -> str:
    secret = (mtproto_secret or "").strip().lower()
    if secret.startswith(("ee", "dd")) and len(secret) >= 34:
        return secret[2:34]
    if len(secret) == 32 and all(ch in "0123456789abcdef" for ch in secret):
        return secret
    return secrets.token_hex(16)


def generate_mtproto_secret() -> str:
    # mtg-multi accepts Telegram transport secrets:
    # - classic secure mode: dd + 16 random bytes (34 hex chars total)
    # - faketls mode: ee + 16 random bytes + domain bytes (hex)
    if MTPROTO_SECRET_MODE == "faketls":
        random_part = secrets.token_hex(16)
        fake_tls_hex = MTPROTO_FAKE_TLS_DOMAIN.encode("utf-8").hex()
        return f"ee{random_part}{fake_tls_hex}"
    return f"dd{secrets.token_hex(16)}"


def sanitize_mtproto_secret(raw_secret: str | None) -> str:
    secret = (raw_secret or "").strip().lower()
    if not secret:
        return generate_mtproto_secret()
    is_hex = all(ch in "0123456789abcdef" for ch in secret)
    if MTPROTO_SECRET_MODE == "classic":
        # Backward-compat: upgrade old 32-hex secret to secure dd-prefixed format.
        if len(secret) == 32 and is_hex:
            return f"dd{secret}"
        if len(secret) == 34 and secret.startswith("dd") and is_hex:
            return secret
        return generate_mtproto_secret()
    if MTPROTO_SECRET_MODE == "faketls":
        fake_tls_hex = MTPROTO_FAKE_TLS_DOMAIN.encode("utf-8").hex()
        if secret.startswith("ee") and secret.endswith(fake_tls_hex) and is_hex and len(secret) > 34:
            return secret
        return generate_mtproto_secret()
    return generate_mtproto_secret()


def restore_mtproto_secret(raw_secret: str | None, raw_link: str | None = None) -> str:
    """
    Preserve MTProto secret from backups to keep generated tg:// links stable.
    Falls back to a generated secret only when backup data does not contain
    a usable secret value.
    """
    secret = (raw_secret or "").strip().lower()
    if secret:
        is_hex = all(ch in "0123456789abcdef" for ch in secret)
        if is_hex and len(secret) >= 34 and len(secret) % 2 == 0 and secret.startswith(("dd", "ee")):
            return secret

    link = (raw_link or "").strip()
    if link:
        try:
            parsed = urlparse(link)
            if parsed.scheme == "tg":
                secret_param = parse_qs(parsed.query).get("secret", [])
                if secret_param:
                    extracted = secret_param[0].strip().lower()
                    is_hex = all(ch in "0123456789abcdef" for ch in extracted)
                    if is_hex and len(extracted) >= 34 and len(extracted) % 2 == 0 and extracted.startswith(("dd", "ee")):
                        return extracted
        except Exception:
            pass
    return generate_mtproto_secret()


def render_mtproto_config(
    users: list[ProxyUser], settings: PanelSettings, *, apply_upstream_chain: bool
) -> str:
    """telemt config: per-user secrets, optional per-user ad tags, optional SOCKS upstream."""
    now = datetime.now(timezone.utc)
    enabled_users: list[tuple[str, str]] = []
    web_users: list[str] = []
    ad_tags: list[tuple[str, str]] = []
    web_active = web_proxy_runtime_enabled()
    for u in users:
        wants_web = web_active and bool(getattr(u, "allow_web", False))
        if (
            not (u.allow_mtproto or wants_web)
            or not u.mtproto_secret
            or not user_has_proxy_access(u, now)
        ):
            continue
        enabled_users.append((u.username, mtproto_secret_to_telemt_user_secret(str(u.mtproto_secret))))
        if wants_web:
            web_users.append(u.username)
        if u.allow_mtproto and u.mtproto_ad_enabled and u.mtproto_ad_tag:
            ad_tags.append((u.username, str(u.mtproto_ad_tag).lower()))
    if not enabled_users:
        enabled_users = [("disabled_user", secrets.token_hex(16))]
    lines = [
        "# Generated by proxy-admin-panel",
        "",
        "[general]",
        # На этом хосте IP Telegram напрямую недоступны, а sing-box SOCKS
        # не отдаёт BND.ADDR. С ME telemt навсегда остаётся в direct-fallback
        # и таймаутит на DC. Через VLESS-цепочку DC нужно слать в SOCKS.
        "use_middle_proxy = false" if apply_upstream_chain else "use_middle_proxy = true",
        'log_level = "normal"',
        "",
        "[general.modes]",
        "classic = false",
        "secure = false",
        "tls = true",
        "",
        "[censorship]",
        f'tls_domain = "{MTPROTO_FAKE_TLS_DOMAIN}"',
        "mask = true",
        "tls_emulation = true",
        "",
        "[server]",
        f"port = {MTPROTO_INTERNAL_PORT}",
        "",
        "[[server.listeners]]",
        'ip = "0.0.0.0"',
        "",
    ]
    if web_users:
        lines.extend(render_web_listener_lines())
    lines += [
        "[server.api]",
        "enabled = true",
        'listen = "0.0.0.0:9090"',
        'whitelist = ["0.0.0.0/0", "::/0"]',
        "",
        "[access.users]",
    ]
    for username, secret in enabled_users:
        lines.append(f'"{username}" = "{secret}"')
    lines.append("")
    if ad_tags:
        lines.append("[access.user_ad_tags]")
        for username, tag in ad_tags:
            lines.append(f'"{username}" = "{tag}"')
        lines.append("")
    if apply_upstream_chain:
        lines.extend(
            [
                "[[upstreams]]",
                'type = "socks5"',
                f'address = "{SINGBOX_SOCKS_HOST}:{SINGBOX_SOCKS_PORT}"',
                "weight = 1",
                "enabled = true",
                "",
            ]
        )
    if web_users:
        lines.extend(render_web_section_lines(web_users))
    return "\n".join(lines)


def _toml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def web_proxy_public_ip() -> str:
    return WEB_PROXY_PUBLIC_IP or (detect_public_ip() or "")


def web_proxy_runtime_enabled() -> bool:
    """WEB-прокси включается только если задан домен (нужен сертификат на :443) и известен публичный IP."""
    return bool(WEB_PROXY_ENABLED and WEB_PROXY_PUBLIC_HOST and web_proxy_public_ip())


def render_web_listener_lines() -> list[str]:
    return [
        "[[server.listeners]]",
        'ip = "0.0.0.0"',
        f"port = {WEB_PROXY_INTERNAL_PORT}",
        'transport = "web"',
        "proxy_protocol = false",
        "reuse_allow = false",
        'web_client_ip_source = "x_forwarded_for"',
        f"web_trusted_proxy_cidrs = [{_toml_str(WEB_PROXY_TRUSTED_CIDR)}]",
        "",
    ]


def render_web_section_lines(web_users: list[str]) -> list[str]:
    profiles_cap = max(64, ((len(web_users) + 63) // 64) * 64)
    lines = [
        "[web]",
        "enabled = true",
        f"carrier = {_toml_str(WEB_PROXY_CARRIER)}",
        "",
        "[web.limits]",
        f"max_profiles = {profiles_cap}",
        "",
        "[[web.vhosts]]",
        f"host = {_toml_str(WEB_PROXY_PUBLIC_HOST)}",
        f"base_path = {_toml_str(WEB_PROXY_BASE_PATH)}",
        f"public_addr = {_toml_str(web_proxy_public_ip() + ':443')}",
        "",
        "[web.vhosts.decoy]",
        'mode = "static_directory"',
        f"directory = {_toml_str(WEB_PROXY_DECOY_DIR)}",
        'index = "index.html"',
        "",
    ]
    for username in web_users:
        lines.extend(
            [
                "[[web.vhosts.profiles]]",
                f"user = {_toml_str(username)}",
                'secret_mode = "dd"',
                "max_sessions = 8",
                "",
            ]
        )
    return lines


_WEB_DECOY_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Brathe</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font-family:Georgia,serif;
background:linear-gradient(135deg,#0f2a2e,#1d4d4f);color:#e9f1ef}h1{font-weight:400;letter-spacing:.08em}</style>
</head><body><h1>brathe</h1></body></html>
"""


def ensure_web_decoy_site() -> None:
    """Статический сайт-приманка для telemt WEB (каталог на общем томе с контейнером mtproto)."""
    decoy_dir = MTPROTO_CONFIG_PATH.parent / "web-decoy"
    index = decoy_dir / "index.html"
    if index.exists():
        return
    decoy_dir.mkdir(parents=True, exist_ok=True)
    index.write_text(_WEB_DECOY_HTML, encoding="utf-8")


def user_web_proxy_link(secret: str) -> str:
    core = mtproto_secret_to_telemt_user_secret(secret)
    if not WEB_PROXY_BASE_PATH:
        return f"tg://webproxy?server={quote(WEB_PROXY_PUBLIC_HOST)}&secret=dd{core}"
    # Path vhost: secret is unpadded base64url of 0x70 || 0xdd || 16-byte user secret.
    marked = bytes([0x70, 0xDD]) + bytes.fromhex(core)
    secret_b64 = base64.urlsafe_b64encode(marked).decode("ascii").rstrip("=")
    server = quote(f"{WEB_PROXY_PUBLIC_HOST}/{WEB_PROXY_BASE_PATH}", safe="")
    return f"tg://webproxy?server={server}&secret={secret_b64}"


def sync_mtproto_config(session: Session, *, apply_upstream_chain: bool) -> None:
    users = session.scalars(select(ProxyUser).order_by(ProxyUser.id.asc())).all()
    settings = get_panel_settings(session)
    content = render_mtproto_config(users, settings, apply_upstream_chain=apply_upstream_chain)
    MTPROTO_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    ensure_web_decoy_site()
    tmp_path = MTPROTO_CONFIG_PATH.with_suffix(".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(MTPROTO_CONFIG_PATH)


def normalize_mtproto_secrets(session: Session) -> None:
    users = session.scalars(
        select(ProxyUser).where(or_(ProxyUser.allow_mtproto == True, ProxyUser.allow_web == True))
    ).all()
    changed = False
    for user in users:
        if user.mtproto_secret and str(user.mtproto_secret).strip():
            continue
        user.mtproto_secret = generate_mtproto_secret()
        changed = True
    if changed:
        session.commit()


def _docker_exec(service_name: str, cmd: list[str], timeout: float = 30.0) -> tuple[int, str]:
    """Выполняет команду в контейнере compose-сервиса; возвращает (exit_code, combined_output)."""
    ids = _docker_container_ids_by_service(service_name)
    if not ids:
        return 1, f"service {service_name} not found"
    cid = ids[0]
    create_body = json.dumps(
        {"AttachStdout": True, "AttachStderr": True, "Cmd": cmd},
        separators=(",", ":"),
    ).encode("utf-8")
    status, payload = _docker_http_request(
        "POST", f"/containers/{cid}/exec", create_body, timeout=timeout
    )
    if status not in (200, 201):
        return 1, f"exec create failed status={status}"
    try:
        exec_id = json.loads(payload.decode("utf-8") or "{}").get("Id")
    except json.JSONDecodeError:
        exec_id = None
    if not exec_id:
        return 1, "exec create: no Id"
    start_body = json.dumps({"Detach": False, "Tty": False}, separators=(",", ":")).encode("utf-8")
    status, payload = _docker_http_request(
        "POST", f"/exec/{exec_id}/start", start_body, timeout=timeout
    )
    if status not in (200, 201):
        return 1, f"exec start failed status={status}"
    # Docker multiplexed stream: strip stream headers roughly for logs.
    out_raw = payload or b""
    text_out = out_raw.decode("utf-8", errors="replace")
    status, insp = _docker_http_request("GET", f"/exec/{exec_id}/json", timeout=timeout)
    exit_code = 1
    if status == 200:
        try:
            exit_code = int(json.loads(insp.decode("utf-8") or "{}").get("ExitCode", 1))
        except (json.JSONDecodeError, TypeError, ValueError):
            exit_code = 1
    return exit_code, text_out.strip()


def validate_singbox_config_content(content: str) -> None:
    """Пишет временный JSON и гоняет `sing-box check` до применения основного конфига."""
    SINGBOX_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    validate_path = SINGBOX_CONFIG_PATH.parent / "config.validate.json"
    validate_path.write_text(content, encoding="utf-8")
    code, out = _docker_exec(
        "sing-box",
        ["sing-box", "check", "-c", "/etc/sing-box/config.validate.json"],
        timeout=40.0,
    )
    try:
        validate_path.unlink(missing_ok=True)
    except OSError:
        pass
    if code != 0:
        detail = (out or "sing-box check failed")[:400]
        raise ValueError(f"Конфиг sing-box невалиден: {detail}")


def fetch_subscription_nodes(url: str) -> list[dict]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "proxy-admin-panel/1.1",
            "Accept": "*/*",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read()
    return parse_subscription_body(raw)


def refresh_vless_subscription(
    session: Session,
    settings: PanelSettings | None = None,
    *,
    force_restart: bool = False,
) -> tuple[bool, str]:
    """
    Тянет подписку, валидирует конфиг, обновляет кэш.
    При ошибке fetch оставляет последний рабочий набор.
    Возвращает (changed_runtime, status_message).
    """
    settings = settings or get_panel_settings(session)
    url = (getattr(settings, "vless_subscription_url", None) or "").strip()
    if not url:
        return False, "URL подписки не задан"
    old_nodes = load_nodes_cache(getattr(settings, "vless_subscription_cache", None))
    try:
        nodes = fetch_subscription_nodes(url)
    except Exception as exc:
        msg = f"подписка недоступна, оставлен кэш ({len(old_nodes)} узл.): {type(exc).__name__}"
        settings.vless_subscription_last_status = msg[:500]
        session.commit()
        return False, msg

    try:
        content = build_singbox_config_nodes(nodes, enabled=True)
        validate_singbox_config_content(content)
    except ValueError as exc:
        msg = f"новый набор отклонён, кэш сохранён: {exc}"
        settings.vless_subscription_last_status = msg[:500]
        session.commit()
        return False, msg

    changed = nodes_fingerprint(nodes) != nodes_fingerprint(old_nodes)
    settings.vless_subscription_cache = serialize_nodes_cache(nodes)
    settings.vless_subscription_node_count = len(nodes)
    settings.vless_subscription_updated_at = datetime.now(timezone.utc)
    settings.vless_subscription_last_status = f"ok, узлов: {len(nodes)}"
    session.commit()
    session.refresh(settings)

    if not settings.vless_enabled:
        return False, settings.vless_subscription_last_status

    if changed or force_restart:
        settings.vless_singbox_restart_pending = True
        session.commit()
        sync_proxy_config(session)
        ok, restart_msg = restart_vless_runtime_services()
        settings.vless_singbox_restart_pending = not ok
        session.commit()
        sync_proxy_config(session)
        if not ok:
            return True, f"узлы обновлены, рестарт не удался: {restart_msg}"
        return True, settings.vless_subscription_last_status

    # Набор тот же — достаточно пересобрать JSON на диске без рестарта.
    sync_singbox_config(session, settings)
    return False, settings.vless_subscription_last_status


def sync_singbox_config(session: Session, settings: PanelSettings | None = None) -> None:
    settings = settings or get_panel_settings(session)
    content = singbox_config_direct_only()
    if settings.vless_enabled:
        try:
            nodes = vless_nodes_from_settings(settings)
            if nodes:
                content = build_singbox_config_nodes(nodes, enabled=True)
        except ValueError:
            content = singbox_config_direct_only()
    SINGBOX_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = SINGBOX_CONFIG_PATH.with_suffix(".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(SINGBOX_CONFIG_PATH)


def sync_proxy_config(session: Session) -> None:
    users = session.scalars(select(ProxyUser).order_by(ProxyUser.id.asc())).all()
    settings = get_panel_settings(session)
    # Сначала JSON на диск — иначе проба может пойти против старого режима sing-box.
    sync_singbox_config(session, settings)
    apply_chain = vless_proxy_chain_active(settings)
    content = render_proxy_config(users, settings, apply_upstream_chain=apply_chain)
    PROXY_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = PROXY_CONFIG_PATH.with_suffix(".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(PROXY_CONFIG_PATH)
    sync_mtproto_config(session, apply_upstream_chain=apply_chain)


def _normalize_mtproto_user_stat(stat: dict) -> dict:
    if "bytes_in" in stat or "bytes_out" in stat:
        in_total = int(stat.get("bytes_in", 0))
        out_total = int(stat.get("bytes_out", 0))
    else:
        total_octets = int(stat.get("total_octets", 0))
        in_total = total_octets // 2
        out_total = total_octets - in_total
    return {
        "bytes_in": in_total,
        "bytes_out": out_total,
        "connections": int(stat.get("current_connections", stat.get("connections", 0))),
        "unique_ips": int(stat.get("active_unique_ips", 0)),
    }


def _mtproto_stats_rows(payload: dict) -> list[tuple[str, dict]]:
    users_payload = payload.get("users")
    if isinstance(users_payload, dict):
        return [
            (name, _normalize_mtproto_user_stat(stat))
            for name, stat in users_payload.items()
            if isinstance(stat, dict)
        ]
    if payload.get("ok") and isinstance(payload.get("data"), list):
        rows: list[tuple[str, dict]] = []
        for item in payload["data"]:
            if not isinstance(item, dict):
                continue
            username = str(item.get("username") or "").strip()
            if not username:
                continue
            rows.append((username, _normalize_mtproto_user_stat(item)))
        return rows
    return []


def poll_mtproto_stats(session: Session) -> None:
    try:
        with urllib.request.urlopen(MTPROTO_STATS_URL, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    stat_rows = _mtproto_stats_rows(payload)
    if not stat_rows:
        return

    seen_usernames: set[str] = set()
    db_users = session.scalars(select(ProxyUser).where(ProxyUser.username.in_([r[0] for r in stat_rows]))).all()
    by_username = {u.username: u for u in db_users}
    for username, stat in stat_rows:
        if username not in by_username:
            continue
        user = by_username[username]
        if not (user.allow_mtproto or user.allow_web):
            continue
        seen_usernames.add(username)
        in_total = int(stat.get("bytes_in", 0))
        out_total = int(stat.get("bytes_out", 0))
        connections_total = int(stat.get("connections", 0))
        unique_ips_total = int(stat.get("unique_ips", 0))
        user.connections_mtproto = connections_total
        user.connections_mtproto_ips = unique_ips_total

        state = session.get(MTProtoUserState, username)
        if state is None:
            state = MTProtoUserState(
                username=username,
                last_in_bytes=in_total,
                last_out_bytes=out_total,
                last_connections=connections_total,
            )
            session.add(state)
            continue

        delta_in = max(0, in_total - state.last_in_bytes)
        delta_out = max(0, out_total - state.last_out_bytes)
        delta_conn = max(0, connections_total - state.last_connections)
        has_activity = bool(delta_in or delta_out or delta_conn or connections_total > 0)
        if has_activity:
            mark_user_online_activity(user)
            if user_has_proxy_access(user):
                user.traffic_in_bytes += delta_in
                user.traffic_out_bytes += delta_out
                user.traffic_bytes += delta_in + delta_out
                user.requests_count += delta_conn

        state.last_in_bytes = in_total
        state.last_out_bytes = out_total
        state.last_connections = connections_total

    mtproto_users = session.scalars(
        select(ProxyUser).where(or_(ProxyUser.allow_mtproto.is_(True), ProxyUser.allow_web.is_(True)))
    ).all()
    for user in mtproto_users:
        if user.username not in seen_usernames:
            user.connections_mtproto = 0
            user.connections_mtproto_ips = 0


def sample_traffic(session: Session, now: datetime) -> None:
    users = session.scalars(select(ProxyUser).order_by(ProxyUser.id.asc())).all()
    total_in = 0
    total_out = 0
    total_all = 0
    for user in users:
        total_in += user.traffic_in_bytes
        total_out += user.traffic_out_bytes
        total_all += user.traffic_bytes
        if TRAFFIC_SAMPLES_PER_USER:
            session.add(
                TrafficSample(
                    user_id=user.id,
                    captured_at=now,
                    traffic_in_bytes=user.traffic_in_bytes,
                    traffic_out_bytes=user.traffic_out_bytes,
                    traffic_bytes=user.traffic_bytes,
                )
            )
    session.add(
        TrafficSample(
            user_id=None,
            captured_at=now,
            traffic_in_bytes=total_in,
            traffic_out_bytes=total_out,
            traffic_bytes=total_all,
        )
    )


def service_name_to_protocol(service: str) -> str | None:
    name = service.strip().lower()
    if name in ("proxy", "http", "httpproxy"):
        return "http"
    if name in ("socks", "socks5"):
        return "socks5"
    return None


def session_key_from_client(client_ip: str, client_port: str) -> str | None:
    ip = client_ip.strip()
    port = client_port.strip()
    if not ip or ip == "-" or not port or port == "-":
        return None
    try:
        port_num = int(port)
    except ValueError:
        return None
    if port_num <= 0 or port_num > 65535:
        return None
    return f"{ip}:{port_num}"


def parse_log_timestamp(ts_raw: str) -> datetime | None:
    """Parse 3proxy log timestamp field into UTC datetime."""
    raw = (ts_raw or "").strip()
    if not raw or raw in (".", "T", "t", "-"):
        return None
    # Legacy / broken macros sometimes prefix a literal letter: yMMDDHHMMSS
    if len(raw) == 13 and raw[0].isalpha() and raw[1:].isdigit():
        raw = raw[1:]
    try:
        ts_epoch = float(raw)
        # Heuristic: real epoch seconds are 10+ digits for modern dates
        if ts_epoch >= 1_000_000_000:
            return datetime.fromtimestamp(ts_epoch, tz=timezone.utc)
    except (ValueError, OSError, OverflowError):
        pass
    if raw.isdigit() and len(raw) == 12:
        try:
            return datetime.strptime(raw, "%y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    if raw.isdigit() and len(raw) == 10:
        try:
            mmddhhmmss = datetime.strptime(raw, "%m%d%H%M%S")
        except ValueError:
            return None
        now = datetime.now(timezone.utc)
        year = now.year
        candidate = mmddhhmmss.replace(year=year, tzinfo=timezone.utc)
        # New-year wrap: log from Dec read in Jan → previous year
        if candidate - now > timedelta(days=180):
            candidate = candidate.replace(year=year - 1)
        elif now - candidate > timedelta(days=180):
            candidate = candidate.replace(year=year + 1)
        return candidate
    return None


def parse_traffic_line(
    line: str,
) -> tuple[str, int, int, datetime | None, str | None, str | None, str | None] | None:
    parts = line.strip().split("|")
    if len(parts) not in (4, 7):
        return None
    ts_str, username, incoming, outgoing = parts[0], parts[1], parts[2], parts[3]
    if not username or username == "-":
        return None
    try:
        in_bytes = int(incoming)
        out_bytes = int(outgoing)
    except ValueError:
        return None
    logged_at = parse_log_timestamp(ts_str)
    protocol: str | None = None
    session_key: str | None = None
    client_ip: str | None = None
    if len(parts) == 7:
        protocol = service_name_to_protocol(parts[4])
        client_ip = parts[5].strip()
        if not client_ip or client_ip == "-":
            client_ip = None
        session_key = session_key_from_client(parts[5], parts[6])
    return username, in_bytes, out_bytes, logged_at, protocol, session_key, client_ip


def upsert_proxy_sessions(
    session: Session,
    updates: list[tuple[str, str, str, str, datetime]],
) -> None:
    if not updates:
        return
    merged: dict[tuple[str, str, str], tuple[str, datetime]] = {}
    for username, protocol, session_key, client_ip, last_seen in updates:
        key = (username, protocol, session_key)
        seen = as_utc_naive(last_seen)
        prev = merged.get(key)
        if prev is None or seen > prev[1]:
            merged[key] = (client_ip, seen)
    for (username, protocol, session_key), (client_ip, last_seen) in merged.items():
        row = session.get(ProxyActiveSession, (username, protocol, session_key))
        if row is None:
            session.add(
                ProxyActiveSession(
                    username=username,
                    protocol=protocol,
                    session_key=session_key,
                    client_ip=client_ip,
                    last_seen_at=last_seen,
                )
            )
        else:
            if client_ip:
                row.client_ip = client_ip
            prev_seen = as_utc_naive(row.last_seen_at) if row.last_seen_at is not None else None
            if prev_seen is None or last_seen > prev_seen:
                row.last_seen_at = last_seen


def refresh_proxy_connection_counts(session: Session, now: datetime) -> None:
    cutoff = as_utc_naive(now) - timedelta(seconds=max(1, CONNECTION_SESSION_TTL_SECONDS))
    session.execute(delete(ProxyActiveSession).where(ProxyActiveSession.last_seen_at < cutoff))

    count_rows = session.execute(
        select(
            ProxyActiveSession.username,
            ProxyActiveSession.protocol,
            func.count(),
        ).group_by(ProxyActiveSession.username, ProxyActiveSession.protocol)
    ).all()
    ip_rows = session.execute(
        select(
            ProxyActiveSession.username,
            ProxyActiveSession.protocol,
            func.count(func.distinct(ProxyActiveSession.client_ip)),
        )
        .where(ProxyActiveSession.client_ip != "")
        .group_by(ProxyActiveSession.username, ProxyActiveSession.protocol)
    ).all()

    counts_by_user: dict[str, dict[str, int]] = {}
    ips_by_user: dict[str, dict[str, int]] = {}
    for username, protocol, count in count_rows:
        counts_by_user.setdefault(username, {"http": 0, "socks5": 0})[protocol] = int(count)
    for username, protocol, ip_count in ip_rows:
        ips_by_user.setdefault(username, {"http": 0, "socks5": 0})[protocol] = int(ip_count)

    stale_users = session.scalars(
        select(ProxyUser).where(
            or_(
                ProxyUser.connections_http > 0,
                ProxyUser.connections_http_ips > 0,
                ProxyUser.connections_socks5 > 0,
                ProxyUser.connections_socks5_ips > 0,
            )
        )
    ).all()
    active_usernames = set(counts_by_user.keys()) | set(ips_by_user.keys())
    for user in stale_users:
        if user.username not in active_usernames:
            user.connections_http = 0
            user.connections_http_ips = 0
            user.connections_socks5 = 0
            user.connections_socks5_ips = 0

    if not active_usernames:
        return
    users = session.scalars(select(ProxyUser).where(ProxyUser.username.in_(list(active_usernames)))).all()
    for user in users:
        counts = counts_by_user.get(user.username, {})
        ips = ips_by_user.get(user.username, {})
        user.connections_http = counts.get("http", 0)
        user.connections_http_ips = ips.get("http", 0)
        user.connections_socks5 = counts.get("socks5", 0)
        user.connections_socks5_ips = ips.get("socks5", 0)


def traffic_worker(stop_event: threading.Event) -> None:
    last_access_sync = 0.0
    last_connection_stats = 0.0
    last_mtproto_poll = 0.0
    prune_tick = 0
    while not stop_event.is_set():
        try:
            now_mono = time.monotonic()
            now_dt = datetime.now(timezone.utc)
            do_connections = (now_mono - last_connection_stats) >= CONNECTION_STATS_INTERVAL_SECONDS
            do_mtproto = (now_mono - last_mtproto_poll) >= MTPROTO_POLL_INTERVAL_SECONDS

            PROXY_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            if not PROXY_LOG_PATH.exists():
                PROXY_LOG_PATH.touch()

            with SessionLocal() as session:
                state = session.get(TrafficState, 1)
                if state is None:
                    state = TrafficState(id=1, file_offset=0)
                    session.add(state)
                    session.commit()

                with PROXY_LOG_PATH.open("r", encoding="utf-8", errors="ignore") as log_file:
                    file_size = PROXY_LOG_PATH.stat().st_size
                    if state.file_offset > file_size:
                        state.file_offset = 0
                    log_file.seek(state.file_offset)

                    pending: dict[str, tuple[int, int, int]] = {}
                    log_events: list[TrafficEvent] = []
                    session_updates: list[tuple[str, str, str, str, datetime]] = []
                    first_at_by_user: dict[str, datetime] = {}
                    last_at_by_user: dict[str, datetime] = {}
                    while True:
                        line = log_file.readline()
                        if not line:
                            break
                        parsed = parse_traffic_line(line)
                        if parsed is None:
                            continue
                        username, in_bytes, out_bytes, logged_at, protocol, session_key, client_ip = parsed
                        if logged_at is not None:
                            prev = first_at_by_user.get(username)
                            if prev is None or logged_at < prev:
                                first_at_by_user[username] = logged_at
                            prev_last = last_at_by_user.get(username)
                            if prev_last is None or logged_at > prev_last:
                                last_at_by_user[username] = logged_at
                        if TRAFFIC_EVENTS_ENABLED:
                            log_events.append(
                                TrafficEvent(
                                    username=username,
                                    bytes_in=in_bytes,
                                    bytes_out=out_bytes,
                                    logged_at=logged_at,
                                )
                            )
                        if protocol and session_key:
                            seen_at = logged_at or now_dt
                            session_updates.append(
                                (username, protocol, session_key, client_ip or "", seen_at)
                            )
                        req_count, traffic_in, traffic_out = pending.get(username, (0, 0, 0))
                        pending[username] = (req_count + 1, traffic_in + in_bytes, traffic_out + out_bytes)

                    state.file_offset = log_file.tell()

                    if log_events:
                        session.add_all(log_events)

                    if pending:
                        users = session.scalars(
                            select(ProxyUser).where(ProxyUser.username.in_(list(pending.keys())))
                        ).all()
                        for user in users:
                            req_count, traffic_in, traffic_out = pending[user.username]
                            if req_count or traffic_in or traffic_out:
                                activity_ts = last_at_by_user.get(user.username)
                                if activity_ts is None:
                                    activity_ts = first_at_by_user.get(user.username)
                                mark_user_online_activity(user, activity_ts)
                            user.requests_count += req_count
                            user.traffic_in_bytes += traffic_in
                            user.traffic_out_bytes += traffic_out
                            user.traffic_bytes += traffic_in + traffic_out

                    upsert_proxy_sessions(session, session_updates)
                    if do_mtproto:
                        poll_mtproto_stats(session)
                        last_mtproto_poll = now_mono
                    if do_connections:
                        refresh_proxy_connection_counts(session, now_dt)
                        last_connection_stats = now_mono

                    now_ts = int(now_dt.timestamp())
                    if state.last_sample_ts == 0 or now_ts - state.last_sample_ts >= TRAFFIC_SAMPLING_INTERVAL_SECONDS:
                        sample_traffic(session, now_dt)
                        state.last_sample_ts = now_ts

                    prune_tick += 1
                    if prune_tick >= 50:
                        prune_tick = 0
                        pruned_events = maybe_prune_traffic_events(session)
                        pruned_samples = maybe_prune_traffic_samples(session)
                        if pruned_events or pruned_samples:
                            session.commit()
                            maybe_sqlite_vacuum_if_needed()

                    session.commit()

                    should_resync = bool(pending) or (
                        now_mono - last_access_sync >= ACCESS_RESYNC_INTERVAL_SECONDS
                    )
                    if should_resync:
                        last_access_sync = now_mono
                        with SessionLocal() as sync_session:
                            sync_proxy_config(sync_session)
        except Exception:
            # Worker must survive temporary file/db errors — but log so freezes are visible.
            logging.getLogger("traffic_worker").exception("traffic_worker iteration failed")
        stop_event.wait(TRAFFIC_POLL_INTERVAL_SECONDS)


def validate_protocol_selection(allow_http: bool) -> None:
    if not allow_http:
        raise HTTPException(status_code=400, detail="At least one protocol must be enabled")


def _protocol_ok_extended(allow_http: bool, allow_mtproto: bool, allow_web: bool = False) -> None:
    if not allow_http and not allow_mtproto and not allow_web:
        raise ValueError("At least one protocol must be enabled")


def validate_protocol_selection_extended(allow_http: bool, allow_mtproto: bool, allow_web: bool = False) -> None:
    try:
        _protocol_ok_extended(allow_http, allow_mtproto, allow_web)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


def _prepare_user_row_for_create(payload: UserCreate, db: Session) -> tuple[ProxyUser, bool]:
    _protocol_ok_extended(payload.allow_http, payload.allow_mtproto, payload.allow_web)
    if payload.expires_at is not None:
        exp = payload.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= datetime.now(timezone.utc):
            raise ValueError("expires_at must be in the future")
    existing = db.scalar(select(ProxyUser).where(ProxyUser.username == payload.username))
    if existing:
        raise ValueError("Username already exists")
    password_generated = payload.password is None
    final_password = generate_proxy_user_password() if password_generated else payload.password
    assert final_password is not None
    ad_enabled, ad_channel, ad_tag = validate_mtproto_ad_settings(
        allow_mtproto=payload.allow_mtproto,
        ad_enabled=payload.mtproto_ad_enabled,
        ad_channel=payload.mtproto_ad_channel,
        ad_tag=payload.mtproto_ad_tag,
    )
    user = ProxyUser(
        username=payload.username,
        password=final_password,
        allow_http=payload.allow_http,
        allow_socks5=False,
        allow_mtproto=payload.allow_mtproto,
        allow_web=payload.allow_web,
        mtproto_secret=generate_mtproto_secret() if (payload.allow_mtproto or payload.allow_web) else None,
        mtproto_ad_enabled=ad_enabled,
        mtproto_ad_channel=ad_channel,
        mtproto_ad_tag=ad_tag,
        expires_at=payload.expires_at,
        traffic_limit_bytes=payload.traffic_limit_bytes,
    )
    return user, password_generated


def _normalize_import_header(cell: str) -> str:
    return cell.strip().lower().replace(" ", "_").replace("\ufeff", "")


def _map_import_columns(headers: list[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for i, raw in enumerate(headers):
        norm = _normalize_import_header(raw)
        for canon, aliases in IMPORT_HEADER_ALIASES.items():
            if canon in result:
                continue
            if norm == canon or norm in aliases:
                result[canon] = i
                break
    return result


def _parse_import_bool_cell(raw: str, default: bool) -> bool:
    v = (raw or "").strip().lower()
    if not v:
        return default
    if v in ("да", "yes", "1", "true", "y", "on"):
        return True
    if v in ("нет", "no", "0", "false", "n", "off"):
        return False
    raise ValueError(f"invalid boolean value: {raw!r}")


def _parse_import_expires_at(s: str) -> datetime | None:
    s = (s or "").strip()
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise ValueError("invalid expires_at (use ISO-8601, e.g. 2030-12-31T23:59:59Z)") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_import_limit_gb(s: str) -> int | None:
    s = (s or "").strip()
    if not s:
        return None
    try:
        gb = float(s.replace(",", "."))
    except ValueError as exc:
        raise ValueError("invalid traffic_limit_gb") from exc
    if gb < 0:
        raise ValueError("traffic_limit_gb must be >= 0")
    return int(round(gb * (1024**3)))


def _csv_rows_from_text(content: str) -> list[list[str]]:
    text = content.lstrip("\ufeff")
    if not text.strip():
        return []
    first_line = text.splitlines()[0]
    delim = ";" if first_line.count(";") >= first_line.count(",") else ","
    return list(csv.reader(io.StringIO(text), delimiter=delim))


def _row_to_user_create(cols: dict[str, int], row: list[str]) -> UserCreate:
    def cell(col: str) -> str:
        if col not in cols:
            return ""
        j = cols[col]
        if j >= len(row):
            return ""
        return row[j].strip()

    username = _normalize_import_username(cell("username"))

    pw_raw = cell("password")
    password: str | None = pw_raw if pw_raw else None

    allow_http = _parse_import_bool_cell(cell("allow_http"), True) if "allow_http" in cols else True
    allow_mtproto = _parse_import_bool_cell(cell("allow_mtproto"), False) if "allow_mtproto" in cols else False
    allow_web = _parse_import_bool_cell(cell("allow_web"), allow_mtproto) if "allow_web" in cols else allow_mtproto

    expires_at: datetime | None = None
    if "expires_at" in cols:
        expires_at = _parse_import_expires_at(cell("expires_at"))

    traffic_limit_bytes: int | None = None
    if "traffic_limit_gb" in cols:
        traffic_limit_bytes = _parse_import_limit_gb(cell("traffic_limit_gb"))

    return UserCreate(
        username=username,
        password=password,
        allow_http=allow_http,
        allow_mtproto=allow_mtproto,
        allow_web=allow_web,
        expires_at=expires_at,
        traffic_limit_bytes=traffic_limit_bytes,
    )


def _normalize_import_username(raw: str) -> str:
    """
    Нормализация логина только для CSV-импорта:
    - пробелы -> "_"
    - запрещённые в 3proxy/валидации символы ":" и "|" -> "_"
    - повторные "_" схлопываются
    """
    s = (raw or "").strip()
    if not s:
        raise ValueError("username is required")
    s = re.sub(r"\s+", "_", s)
    s = s.replace(":", "_").replace("|", "_")
    s = re.sub(r"_+", "_", s)
    if len(s) > 64:
        s = s[:64]
    if len(s) < 3:
        raise ValueError("username is too short after normalization")
    return s


def _make_unique_import_username(base: str, taken: set[str]) -> str:
    """
    Делает username уникальным относительно уже занятых (БД + текущий импорт).
    Формат: base, base_2, base_3, ...
    """
    candidate = base
    if candidate not in taken:
        taken.add(candidate)
        return candidate
    i = 2
    while True:
        suffix = f"_{i}"
        root = base[: max(1, 64 - len(suffix))]
        candidate = f"{root}{suffix}"
        if candidate not in taken:
            taken.add(candidate)
            return candidate
        i += 1


def _now_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def _sign_value(value: str) -> str:
    return hmac.new(PANEL_SECRET_KEY.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def make_session_cookie(username: str) -> str:
    payload = {"u": username, "exp": _now_ts() + SESSION_TTL_SECONDS}
    payload_raw = json.dumps(payload, separators=(",", ":"))
    payload_b64 = base64.urlsafe_b64encode(payload_raw.encode("utf-8")).decode("utf-8").rstrip("=")
    signature = _sign_value(payload_b64)
    return f"{payload_b64}.{signature}"


def decode_session_cookie(cookie_value: str | None) -> str | None:
    if not cookie_value or "." not in cookie_value:
        return None
    payload_b64, signature = cookie_value.split(".", 1)
    expected_signature = _sign_value(payload_b64)
    if not hmac.compare_digest(expected_signature, signature):
        return None
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    try:
        payload_raw = base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8")
        payload = json.loads(payload_raw)
    except Exception:
        return None
    if payload.get("exp", 0) < _now_ts():
        return None
    return str(payload.get("u", ""))


def _load_panel_operators() -> dict[str, dict]:
    """Operators from /data/panel_operators.json. Keys are lowercase usernames."""
    global _operators_cache
    now = time.time()
    if _operators_cache and (now - _operators_cache[0]) < _OPERATORS_TTL:
        return _operators_cache[1]
    result: dict[str, dict] = {}
    try:
        if PANEL_OPERATORS_FILE.is_file():
            raw = json.loads(PANEL_OPERATORS_FILE.read_text(encoding="utf-8"))
            items = raw if isinstance(raw, list) else raw.get("operators", []) if isinstance(raw, dict) else []
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                username = str(item.get("username") or "").strip()
                password = str(item.get("password") or "")
                prefix = str(item.get("username_prefix") or item.get("prefix") or "").strip()
                if not username or not password or not prefix:
                    continue
                if username.lower() == ADMIN_USERNAME.lower():
                    logging.getLogger("proxy.panel").warning(
                        "Ignoring operator %r: conflicts with ADMIN_USERNAME", username
                    )
                    continue
                result[username.lower()] = {
                    "username": username,
                    "password": password,
                    "username_prefix": prefix,
                }
    except (OSError, json.JSONDecodeError) as exc:
        logging.getLogger("proxy.panel").warning("Failed to load panel operators: %s", exc)
    _operators_cache = (now, result)
    return result


def _invalidate_operators_cache() -> None:
    global _operators_cache
    _operators_cache = None


def _save_panel_operators(operators: dict[str, dict]) -> None:
    """Persist operators dict (lowercase keys) as a JSON list."""
    items = [
        {
            "username": op["username"],
            "password": op["password"],
            "username_prefix": op["username_prefix"],
        }
        for _, op in sorted(operators.items(), key=lambda kv: kv[1]["username"].lower())
    ]
    PANEL_OPERATORS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = PANEL_OPERATORS_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, PANEL_OPERATORS_FILE)
    try:
        os.chmod(PANEL_OPERATORS_FILE, 0o600)
    except OSError:
        pass
    _invalidate_operators_cache()


def _operator_to_out(op: dict) -> PanelOperatorOut:
    return PanelOperatorOut(
        username=op["username"],
        username_prefix=op["username_prefix"],
        password=op["password"],
    )


def _find_operator(username: str) -> dict | None:
    return _load_panel_operators().get((username or "").strip().lower())


def is_panel_admin(username: str) -> bool:
    return (username or "").strip() == ADMIN_USERNAME


def auth_username_prefix(username: str) -> str | None:
    if is_panel_admin(username):
        return None
    op = _find_operator(username)
    return str(op["username_prefix"]) if op else None


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _username_prefix_filter(prefix: str):
    return ProxyUser.username.like(f"{_escape_like(prefix)}%", escape="\\")


def username_in_scope(auth_username: str, proxy_username: str) -> bool:
    prefix = auth_username_prefix(auth_username)
    if not prefix:
        return True
    return (proxy_username or "").startswith(prefix)


def apply_scope_to_username(auth_username: str, proxy_username: str) -> str:
    """For scoped operators, force username into their template prefix."""
    prefix = auth_username_prefix(auth_username)
    name = (proxy_username or "").strip()
    if not prefix:
        return name
    if name.startswith(prefix):
        return name
    # Operator typed only the suffix (or forgot prefix) — attach template.
    return f"{prefix}{name.lstrip('_')}"


def assert_username_in_scope(auth_username: str, proxy_username: str) -> None:
    if not username_in_scope(auth_username, proxy_username):
        raise HTTPException(status_code=403, detail="Нет доступа к этому пользователю")


def get_scoped_proxy_user(db: Session, user_id: int, auth_username: str) -> ProxyUser:
    user = db.get(ProxyUser, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    assert_username_in_scope(auth_username, user.username)
    return user


def require_auth(request: Request) -> str:
    username = decode_session_cookie(request.cookies.get(SESSION_COOKIE_NAME))
    if not username:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if is_panel_admin(username):
        return username
    if _find_operator(username):
        return username
    raise HTTPException(status_code=401, detail="Unauthorized")


def require_admin(username: str = Depends(require_auth)) -> str:
    if not is_panel_admin(username):
        raise HTTPException(status_code=403, detail="Только для администратора")
    return username


def _authenticate_panel_user(username: str, password: str) -> str | None:
    username = (username or "").strip()
    if not username:
        return None
    if username == ADMIN_USERNAME and hmac.compare_digest(password, ADMIN_PASSWORD):
        return ADMIN_USERNAME
    op = _find_operator(username)
    if op and hmac.compare_digest(password, op["password"]):
        return op["username"]
    return None


def auth_profile(username: str) -> dict:
    prefix = auth_username_prefix(username)
    return {
        "authenticated": True,
        "username": username,
        "is_admin": is_panel_admin(username),
        "username_prefix": prefix,
    }


def _telegram_urlopen(req: urllib.request.Request, *, timeout: float = 30):
    """HTTP(S) к api.telegram.org: при необходимости через sing-box SOCKS (VLESS)."""
    if not TELEGRAM_VIA_SOCKS:
        return urllib.request.urlopen(req, timeout=timeout)
    try:
        import socks  # type: ignore
        from sockshandler import SocksiPyHandler  # type: ignore
    except Exception as exc:  # pragma: no cover
        raise RuntimeError(f"PySocks required for TELEGRAM_VIA_SOCKS: {exc}") from exc
    handler = SocksiPyHandler(socks.SOCKS5, SINGBOX_SOCKS_HOST, SINGBOX_SOCKS_PORT)
    opener = urllib.request.build_opener(handler)
    return opener.open(req, timeout=timeout)


def _telegram_send_message(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    payload: dict = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text[:3900],
        "disable_web_page_preview": True,
    }
    if TELEGRAM_TOPIC_ID:
        try:
            payload["message_thread_id"] = int(TELEGRAM_TOPIC_ID)
        except ValueError:
            pass
    body = json.dumps(payload).encode("utf-8")
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _telegram_urlopen(req, timeout=20) as resp:
            resp.read()
    except Exception as exc:
        detail = ""
        read = getattr(exc, "read", None)
        if callable(read):
            try:
                detail = read().decode("utf-8", "replace")[:300]
            except Exception:
                detail = ""
        logging.getLogger("proxy.panel").warning(
            "Telegram notify failed: %s %s", exc, detail
        )


def notify_panel_change(actor: str, action: str, details: str | None = None) -> None:
    """Fire-and-forget audit log to Telegram topic."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    lines = [
        "🛠 Proxy Admin — изменение",
        f"Кто: {actor}",
        f"Действие: {action}",
    ]
    if details:
        lines.append(details.strip())
    text = "\n".join(lines)
    threading.Thread(target=_telegram_send_message, args=(text,), daemon=True).start()


def parse_backup_schedule(raw: str) -> list[tuple[int, int]]:
    """Parse '09:00,20:00' → [(9,0),(20,0)]. Invalid tokens skipped."""
    out: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for part in (raw or "").split(","):
        token = part.strip()
        if not token:
            continue
        try:
            hh_s, mm_s = token.split(":", 1)
            hh, mm = int(hh_s), int(mm_s)
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                continue
            key = (hh, mm)
            if key in seen:
                continue
            seen.add(key)
            out.append(key)
        except ValueError:
            continue
    return out


def normalize_backup_schedule(raw: str) -> str:
    slots = parse_backup_schedule(raw)
    if not slots:
        raise ValueError("Укажите хотя бы одно время HH:MM (например 09:00,20:00)")
    return ",".join(f"{h:02d}:{m:02d}" for h, m in sorted(slots))


def prune_telegram_backups(retention_days: int) -> int:
    """Delete local telegram backups older than retention_days. Returns removed count."""
    days = max(1, int(retention_days or 7))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    TELEGRAM_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    removed = 0
    for path in TELEGRAM_BACKUP_DIR.glob("panel-telegram-backup-*"):
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            if mtime < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


def _telegram_send_document(file_path: Path, caption: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not configured")
    boundary = f"----PanelBoundary{secrets.token_hex(8)}"
    file_bytes = file_path.read_bytes()
    filename = file_path.name
    parts: list[bytes] = []

    def add_field(name: str, value: str) -> None:
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )

    add_field("chat_id", TELEGRAM_CHAT_ID)
    add_field("caption", caption[:900])
    if TELEGRAM_TOPIC_ID:
        add_field("message_thread_id", str(TELEGRAM_TOPIC_ID))
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="document"; filename="{filename}"\r\n'
            f"Content-Type: application/gzip\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendDocument"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with _telegram_urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except Exception as exc:
        detail = ""
        read = getattr(exc, "read", None)
        if callable(read):
            try:
                detail = read().decode("utf-8", "replace")[:400]
            except Exception:
                detail = ""
        raise RuntimeError(f"Telegram sendDocument failed: {exc}; {detail}") from exc
    data = json.loads(raw)
    if not data.get("ok"):
        raise RuntimeError(f"Telegram sendDocument failed: {raw[:300]}")


def create_and_send_telegram_backup(*, retention_days: int = 7) -> Path:
    """Create gzipped SQLite backup, send via Telegram (SOCKS/VLESS), prune old files."""
    db_path = _sqlite_database_path()
    if db_path is None or not db_path.exists():
        raise RuntimeError("SQLite DB not found")
    TELEGRAM_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    raw_path = TELEGRAM_BACKUP_DIR / f"panel-telegram-backup-{ts}.db"
    gz_path = TELEGRAM_BACKUP_DIR / f"panel-telegram-backup-{ts}.db.gz"
    try:
        _sqlite_backup_file(raw_path)
        with open(raw_path, "rb") as src, gzip.open(gz_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
    finally:
        raw_path.unlink(missing_ok=True)
    try:
        _telegram_send_document(gz_path, f"Proxy Admin backup {ts} UTC")
    except Exception:
        # Keep failed archive for retry/debug; still prune older ones.
        prune_telegram_backups(retention_days)
        raise
    prune_telegram_backups(retention_days)
    return gz_path


_backup_worker_lock = threading.Lock()



def vless_subscription_worker(stop: threading.Event) -> None:
    """Раз в час обновляет VLESS-подписку (если режим subscription включён)."""
    interval = max(60, int(VLESS_SUBSCRIPTION_INTERVAL_SECONDS or 3600))
    while not stop.wait(60):
        try:
            with SessionLocal() as session:
                settings = get_panel_settings(session)
                if not settings.vless_enabled:
                    continue
                if _normalize_vless_source(getattr(settings, "vless_source", None)) != "subscription":
                    continue
                if not (getattr(settings, "vless_subscription_url", None) or "").strip():
                    continue
                updated_at = getattr(settings, "vless_subscription_updated_at", None)
                now = datetime.now(timezone.utc)
                if updated_at is not None:
                    ts = updated_at
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    if (now - ts).total_seconds() < interval:
                        continue
                refresh_vless_subscription(session, settings, force_restart=False)
        except Exception:
            logging.exception("vless subscription worker error")


def telegram_backup_worker(stop: threading.Event) -> None:
    """Every ~30s: if schedule slot matches Europe/Moscow time — send backup once."""
    log = logging.getLogger("proxy.panel.backup")
    while not stop.is_set():
        try:
            with SessionLocal() as session:
                settings = get_panel_settings(session)
                if (
                    settings.telegram_backup_enabled
                    and TELEGRAM_BOT_TOKEN
                    and TELEGRAM_CHAT_ID
                ):
                    try:
                        from zoneinfo import ZoneInfo

                        tz = ZoneInfo(TELEGRAM_BACKUP_TZ)
                    except Exception:
                        tz = timezone(timedelta(hours=3))
                    now_local = datetime.now(tz)
                    slots = parse_backup_schedule(settings.telegram_backup_schedule or "")
                    current = (now_local.hour, now_local.minute)
                    slot_key = now_local.strftime("%Y-%m-%d %H:%M")
                    if current in slots and settings.telegram_backup_last_slot != slot_key:
                        with _backup_worker_lock:
                            # re-read to avoid double send under concurrent manual trigger
                            session.refresh(settings)
                            if settings.telegram_backup_last_slot != slot_key:
                                create_and_send_telegram_backup(
                                    retention_days=int(settings.telegram_backup_retention_days or 7)
                                )
                                settings.telegram_backup_last_slot = slot_key
                                session.commit()
                                log.info("Telegram backup sent for slot %s", slot_key)
        except Exception:
            log.exception("telegram backup worker tick failed")
        stop.wait(30.0)


def _format_bool_ru(value: bool) -> str:
    return "да" if value else "нет"


def _summarize_user_update(before: ProxyUser, payload: UserUpdate) -> str:
    patch = payload.model_dump(exclude_unset=True)
    changes: list[str] = []
    if "password" in patch and patch["password"] is not None:
        changes.append("пароль изменён")
    if "allow_http" in patch and patch["allow_http"] is not None and bool(patch["allow_http"]) != bool(before.allow_http):
        changes.append(f"HTTP: {_format_bool_ru(before.allow_http)} → {_format_bool_ru(bool(patch['allow_http']))}")
    if "allow_mtproto" in patch and patch["allow_mtproto"] is not None and bool(patch["allow_mtproto"]) != bool(before.allow_mtproto):
        changes.append(
            f"MTProto: {_format_bool_ru(before.allow_mtproto)} → {_format_bool_ru(bool(patch['allow_mtproto']))}"
        )
    if "allow_web" in patch and patch["allow_web"] is not None and bool(patch["allow_web"]) != bool(before.allow_web):
        changes.append(f"WEB: {_format_bool_ru(bool(before.allow_web))} → {_format_bool_ru(bool(patch['allow_web']))}")
    if "expires_at" in patch:
        old = before.expires_at.isoformat() if before.expires_at else "∞"
        new = patch["expires_at"].isoformat() if patch["expires_at"] is not None else "∞"
        if old != new:
            changes.append(f"срок: {old} → {new}")
    if "traffic_limit_bytes" in patch:
        old = before.traffic_limit_bytes if before.traffic_limit_bytes is not None else "∞"
        new = patch["traffic_limit_bytes"] if patch["traffic_limit_bytes"] is not None else "∞"
        if old != new:
            changes.append(f"лимит байт: {old} → {new}")
    if patch.get("regenerate_mtproto_secret"):
        changes.append("новый MTProto secret")
    if any(k in patch for k in ("mtproto_ad_enabled", "mtproto_ad_channel", "mtproto_ad_tag")):
        changes.append("настройки MTProto ads")
    return ", ".join(changes) if changes else "без видимых изменений"


def _parse_ip_networks(raw: str) -> list:
    nets = []
    for line in (raw or "").splitlines() or [raw or ""]:
        # strip inline comments
        if "#" in line:
            line = line.split("#", 1)[0]
        for part in re.split(r"[\s,;]+", line.strip()):
            token = part.strip()
            if not token:
                continue
            try:
                if "/" in token:
                    nets.append(ipaddress.ip_network(token, strict=False))
                else:
                    ip = ipaddress.ip_address(token)
                    nets.append(ipaddress.ip_network(f"{ip}/{ip.max_prefixlen}", strict=False))
            except ValueError:
                logging.getLogger("proxy.panel").warning("Invalid PANEL_ALLOW_IPS entry ignored: %r", token)
    return nets


def _load_allow_networks() -> tuple:
    global _allow_nets_cache
    now = time.time()
    if _allow_nets_cache and (now - _allow_nets_cache[0]) < _ALLOW_NETS_TTL:
        return _allow_nets_cache[1]
    nets: list = []
    nets.extend(_parse_ip_networks(PANEL_ALLOW_IPS_RAW.replace(",", "\n")))
    try:
        if PANEL_ALLOW_IPS_FILE.is_file():
            nets.extend(_parse_ip_networks(PANEL_ALLOW_IPS_FILE.read_text(encoding="utf-8")))
    except OSError:
        pass
    # dedupe by string form
    uniq = []
    seen = set()
    for n in nets:
        key = str(n)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(n)
    result = tuple(uniq)
    _allow_nets_cache = (now, result)
    return result


def _client_ip(request: Request) -> str:
    if PANEL_TRUST_X_FORWARDED_FOR:
        xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if xff:
            try:
                ipaddress.ip_address(xff)
                return xff
            except ValueError:
                pass
    if request.client and request.client.host:
        return request.client.host
    return ""


def _ip_allowed(ip_str: str) -> bool:
    nets = _load_allow_networks()
    if not nets:
        return True  # empty pool = no IP filter
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(ip in net for net in nets)


def detect_public_ip() -> str | None:
    global _public_ip_cache
    if _public_ip_cache:
        return _public_ip_cache
    urls = ("https://api.ipify.org", "https://ifconfig.me/ip")
    for url in urls:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                value = response.read().decode("utf-8").strip()
            ipaddress.ip_address(value)
            _public_ip_cache = value
            return value
        except Exception:
            continue
    return None


stop_event = threading.Event()
worker_thread: threading.Thread | None = None


def proxy_chain_delayed_resync_worker(delays_sec: tuple[float, ...] = (25.0, 55.0, 120.0)) -> None:
    """
    sing-box поднимается после healthy backend — первая sync_proxy_config часто идёт без SOCKS,
    и 3proxy остаётся без parent до ручного сохранения настроек. Повторяем синк с задержками.
    """
    elapsed = 0.0
    for target in delays_sec:
        wait = max(0.0, target - elapsed)
        if stop_event.wait(timeout=wait):
            return
        elapsed = target
        try:
            with SessionLocal() as session:
                sync_proxy_config(session)
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global worker_thread
    init_db()
    run_startup_db_maintenance()
    with SessionLocal() as session:
        normalize_mtproto_secrets(session)
        sync_proxy_config(session)
    stop_event.clear()
    worker_thread = threading.Thread(target=traffic_worker, args=(stop_event,), daemon=True)
    worker_thread.start()
    threading.Thread(target=proxy_chain_delayed_resync_worker, daemon=True).start()
    threading.Thread(target=telegram_backup_worker, args=(stop_event,), daemon=True).start()
    threading.Thread(target=vless_subscription_worker, args=(stop_event,), daemon=True).start()
    yield
    stop_event.set()
    if worker_thread and worker_thread.is_alive():
        worker_thread.join(timeout=2)


app = FastAPI(title="Proxy Admin Panel", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="/app/static"), name="static")


@app.middleware("http")
async def panel_ip_allowlist_middleware(request: Request, call_next):
    # Healthcheck всегда с localhost контейнера — не режем.
    if request.url.path == "/health":
        return await call_next(request)
    nets = _load_allow_networks()
    if not nets:
        return await call_next(request)
    ip = _client_ip(request)
    if not _ip_allowed(ip):
        logging.getLogger("proxy.panel").warning(
            "IP blocked: %s %s %s", ip, request.method, request.url.path
        )
        return Response(
            content='{"detail":"Forbidden: IP not in allowlist"}',
            status_code=403,
            media_type="application/json",
        )
    return await call_next(request)


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


def _read_panel_git_revision() -> str:
    try:
        return Path("/app/.git-revision").read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


@app.get("/health")
def health():
    return {"status": "ok", "revision": _read_panel_git_revision()}


class AllowIpsUpdate(BaseModel):
    entries: list[str] = Field(default_factory=list)


@app.get("/api/allow-ips")
def get_allow_ips(request: Request, _auth: str = Depends(require_admin)):
    file_entries: list[str] = []
    try:
        if PANEL_ALLOW_IPS_FILE.is_file():
            for line in PANEL_ALLOW_IPS_FILE.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if s and not s.startswith("#"):
                    file_entries.append(s)
    except OSError:
        pass
    env_entries = [str(n) for n in _parse_ip_networks(PANEL_ALLOW_IPS_RAW)]
    effective = [str(n) for n in _load_allow_networks()]
    return {
        "enabled": bool(effective),
        "client_ip": _client_ip(request),
        "env": env_entries,
        "file": file_entries,
        "file_path": str(PANEL_ALLOW_IPS_FILE),
        "effective": effective,
        "trust_x_forwarded_for": PANEL_TRUST_X_FORWARDED_FOR,
    }


@app.put("/api/allow-ips")
def put_allow_ips(payload: AllowIpsUpdate, _auth: str = Depends(require_admin)):
    global _allow_nets_cache
    cleaned: list[str] = []
    for raw in payload.entries:
        token = (raw or "").strip()
        if not token or token.startswith("#"):
            continue
        try:
            if "/" in token:
                net = ipaddress.ip_network(token, strict=False)
            else:
                ip = ipaddress.ip_address(token)
                net = ipaddress.ip_network(f"{ip}/{ip.max_prefixlen}", strict=False)
            cleaned.append(str(net))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Invalid entry {token!r}: {e}") from e
    PANEL_ALLOW_IPS_FILE.parent.mkdir(parents=True, exist_ok=True)
    body = "# panel IP allowlist — one IP or CIDR per line\n" + "\n".join(cleaned) + ("\n" if cleaned else "")
    PANEL_ALLOW_IPS_FILE.write_text(body, encoding="utf-8")
    _allow_nets_cache = None
    notify_panel_change(
        _auth,
        "обновлён IP allowlist панели",
        f"записей: {len(cleaned)}\n" + (", ".join(cleaned[:20]) if cleaned else "(пусто)"),
    )
    return {
        "ok": True,
        "file": cleaned,
        "effective": [str(n) for n in _load_allow_networks()],
        "enabled": bool(_load_allow_networks()),
    }


@app.post("/api/auth/login")
def login(payload: LoginRequest, response: Response):
    authed = _authenticate_panel_user(payload.username, payload.password)
    if not authed:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    cookie_value = make_session_cookie(authed)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=cookie_value,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )
    return {"status": "ok", **auth_profile(authed)}


@app.post("/api/auth/logout")
def logout(response: Response, _auth: str = Depends(require_auth)):
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"status": "ok"}


@app.get("/api/auth/me")
def auth_me(_auth: str = Depends(require_auth)):
    return auth_profile(_auth)


@app.get("/api/operators", response_model=list[PanelOperatorOut])
def list_operators(_auth: str = Depends(require_admin)):
    ops = _load_panel_operators()
    return [_operator_to_out(op) for _, op in sorted(ops.items(), key=lambda kv: kv[1]["username"].lower())]


@app.post("/api/operators", response_model=PanelOperatorOut)
def create_operator(payload: PanelOperatorCreate, _auth: str = Depends(require_admin)):
    username = payload.username
    if username.lower() == ADMIN_USERNAME.lower():
        raise HTTPException(status_code=400, detail="Нельзя создать оператора с логином администратора")
    ops = dict(_load_panel_operators())
    if username.lower() in ops:
        raise HTTPException(status_code=409, detail="Оператор уже существует")
    password = payload.password or secrets.token_urlsafe(12)
    ops[username.lower()] = {
        "username": username,
        "password": password,
        "username_prefix": payload.username_prefix,
    }
    try:
        _save_panel_operators(ops)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Не удалось сохранить операторов: {exc}") from exc
    created = ops[username.lower()]
    notify_panel_change(
        _auth,
        "создан оператор панели",
        f"login: {created['username']}\nprefix: {created['username_prefix']}\npassword: {created['password']}",
    )
    return _operator_to_out(created)


@app.put("/api/operators/{username}", response_model=PanelOperatorOut)
def update_operator(username: str, payload: PanelOperatorUpdate, _auth: str = Depends(require_admin)):
    key = (username or "").strip().lower()
    ops = dict(_load_panel_operators())
    op = ops.get(key)
    if not op:
        raise HTTPException(status_code=404, detail="Оператор не найден")
    patch = payload.model_dump(exclude_unset=True)
    changes: list[str] = []
    if "password" in patch and patch["password"] is not None:
        op["password"] = patch["password"]
        changes.append(f"пароль: {patch['password']}")
    if "username_prefix" in patch and patch["username_prefix"] is not None:
        old_prefix = op["username_prefix"]
        op["username_prefix"] = patch["username_prefix"]
        changes.append(f"prefix: {old_prefix} → {patch['username_prefix']}")
    if not changes:
        raise HTTPException(status_code=400, detail="Нечего обновлять")
    ops[key] = op
    try:
        _save_panel_operators(ops)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Не удалось сохранить операторов: {exc}") from exc
    notify_panel_change(_auth, "изменён оператор панели", f"login: {op['username']}\n" + "\n".join(changes))
    return _operator_to_out(op)


@app.delete("/api/operators/{username}")
def delete_operator(username: str, _auth: str = Depends(require_admin)):
    key = (username or "").strip().lower()
    ops = dict(_load_panel_operators())
    if key not in ops:
        raise HTTPException(status_code=404, detail="Оператор не найден")
    removed = ops.pop(key)
    try:
        _save_panel_operators(ops)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Не удалось сохранить операторов: {exc}") from exc
    notify_panel_change(
        _auth,
        "удалён оператор панели",
        f"login: {removed['username']}\nprefix: {removed['username_prefix']}",
    )
    return {"status": "deleted", "username": username}


@app.get("/api/meta")
def meta(request: Request, _auth: str = Depends(require_auth)):
    host_value = PROXY_PUBLIC_HOST
    if host_value == "auto":
        forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        host_value = forwarded_host or request.url.hostname or "127.0.0.1"
        host_value = host_value.split(":")[0]
    mtproto_host = MTPROTO_PUBLIC_HOST or detect_public_ip() or host_value
    with SessionLocal() as session:
        ps = get_panel_settings(session)
        vless_active = vless_upstream_active(ps)
        vless_clients_chained_flag = vless_clients_chained(ps)
        vless_pending = bool(ps.vless_singbox_restart_pending)
    return {
        "proxy_public_host": host_value,
        "proxy_public_mtproto_host": mtproto_host,
        "proxy_public_http_port": PROXY_PUBLIC_HTTP_PORT,
        "proxy_public_mtproto_port": MTPROTO_PUBLIC_PORT,
        "web_proxy_enabled": web_proxy_runtime_enabled(),
        "web_proxy_host": WEB_PROXY_PUBLIC_HOST,
        "web_proxy_base_path": WEB_PROXY_BASE_PATH,
        "vless_active": vless_active,
        "vless_clients_chained": vless_clients_chained_flag,
        "vless_singbox_restart_pending": vless_pending,
    }


@app.get("/api/settings/vless", response_model=VlessSettingsOut)
def get_vless_settings(_auth: str = Depends(require_auth), db: Session = Depends(get_db)):
    return _vless_settings_out(get_panel_settings(db))


@app.put("/api/settings/vless", response_model=VlessSettingsOut)
def put_vless_settings(
    payload: VlessSettingsUpdate,
    _auth: str = Depends(require_admin),
    db: Session = Depends(get_db),
):
    s = get_panel_settings(db)
    old_enabled = s.vless_enabled
    old_source = _normalize_vless_source(getattr(s, "vless_source", None))
    old_link = (s.vless_link or "").strip()
    old_sub = (getattr(s, "vless_subscription_url", None) or "").strip()
    source = _normalize_vless_source(payload.vless_source)
    link = (payload.vless_link or "").strip() or None
    sub_url = (payload.vless_subscription_url or "").strip() or None

    if payload.vless_enabled:
        if source == "subscription":
            if not sub_url:
                raise HTTPException(status_code=400, detail="Укажите URL подписки при включении цепочки")
            try:
                u = urlparse(sub_url)
                if u.scheme not in ("http", "https") or not u.netloc:
                    raise ValueError("URL подписки должен быть http(s)://...")
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e
        else:
            if not link:
                raise HTTPException(status_code=400, detail="Укажите ссылку vless:// при включении цепочки")
            try:
                parsed = parse_vless_url(link)
                content = build_singbox_config(parsed, enabled=True)
                validate_singbox_config_content(content)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e

    changed = (
        old_enabled != payload.vless_enabled
        or old_source != source
        or old_link != (link or "")
        or old_sub != (sub_url or "")
    )
    s.vless_enabled = payload.vless_enabled
    s.vless_source = source
    s.vless_link = link
    s.vless_subscription_url = sub_url
    if not payload.vless_enabled:
        s.vless_singbox_restart_pending = False
    db.commit()
    db.refresh(s)

    status_extra = ""
    if payload.vless_enabled and source == "subscription":
        try:
            _changed_runtime, status_extra = refresh_vless_subscription(
                db, s, force_restart=changed
            )
            db.refresh(s)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Не удалось применить подписку: {exc}") from exc
        if not vless_upstream_active(s):
            raise HTTPException(
                status_code=400,
                detail=status_extra or "Подписка не дала рабочих узлов и нет кэша",
            )
    elif changed:
        if payload.vless_enabled and source == "link" and link:
            s.vless_singbox_restart_pending = True
            db.commit()
        sync_proxy_config(db)
        restart_ok, _restart_msg = restart_vless_runtime_services()
        if payload.vless_enabled:
            s.vless_singbox_restart_pending = not restart_ok
            db.commit()
            db.refresh(s)
        sync_proxy_config(db)

    if changed:
        notify_panel_change(
            _auth,
            "изменены настройки VLESS",
            f"enabled: {_format_bool_ru(old_enabled)} → {_format_bool_ru(bool(s.vless_enabled))}\n"
            f"source: {source}\n"
            f"link: {'задан' if s.vless_link else 'пустой'}\n"
            f"subscription: {redact_subscription_url(s.vless_subscription_url) or 'нет'}"
            + (f"\n{status_extra}" if status_extra else ""),
        )
    return _vless_settings_out(s)


@app.post("/api/settings/vless/subscription/refresh", response_model=VlessSettingsOut)
def refresh_vless_subscription_endpoint(
    _auth: str = Depends(require_admin),
    db: Session = Depends(get_db),
):
    s = get_panel_settings(db)
    if _normalize_vless_source(getattr(s, "vless_source", None)) != "subscription":
        raise HTTPException(status_code=400, detail="Режим подписки не включён")
    if not (getattr(s, "vless_subscription_url", None) or "").strip():
        raise HTTPException(status_code=400, detail="URL подписки не задан")
    _changed, msg = refresh_vless_subscription(db, s, force_restart=False)
    db.refresh(s)
    notify_panel_change(_auth, "обновление VLESS-подписки", msg)
    return _vless_settings_out(s)


def _telegram_backup_settings_out(s: PanelSettings) -> TelegramBackupSettingsOut:
    return TelegramBackupSettingsOut(
        enabled=bool(getattr(s, "telegram_backup_enabled", False)),
        schedule=str(getattr(s, "telegram_backup_schedule", None) or "09:00,20:00"),
        retention_days=int(getattr(s, "telegram_backup_retention_days", None) or 7),
        timezone=TELEGRAM_BACKUP_TZ,
        last_slot=getattr(s, "telegram_backup_last_slot", None),
        telegram_configured=bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),
        via_socks=TELEGRAM_VIA_SOCKS,
    )


@app.get("/api/settings/telegram-backup", response_model=TelegramBackupSettingsOut)
def get_telegram_backup_settings(_auth: str = Depends(require_admin), db: Session = Depends(get_db)):
    return _telegram_backup_settings_out(get_panel_settings(db))


@app.put("/api/settings/telegram-backup", response_model=TelegramBackupSettingsOut)
def put_telegram_backup_settings(
    payload: TelegramBackupSettingsUpdate,
    _auth: str = Depends(require_admin),
    db: Session = Depends(get_db),
):
    try:
        schedule = normalize_backup_schedule(payload.schedule)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.enabled and not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        raise HTTPException(
            status_code=400,
            detail="Задайте TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env сервера",
        )
    s = get_panel_settings(db)
    before = (
        f"enabled={bool(s.telegram_backup_enabled)} schedule={s.telegram_backup_schedule} "
        f"retention={s.telegram_backup_retention_days}"
    )
    s.telegram_backup_enabled = bool(payload.enabled)
    s.telegram_backup_schedule = schedule
    s.telegram_backup_retention_days = int(payload.retention_days)
    db.commit()
    db.refresh(s)
    prune_telegram_backups(s.telegram_backup_retention_days)
    notify_panel_change(
        _auth,
        "изменены настройки Telegram-бэкапов",
        f"{before}\n→ enabled={s.telegram_backup_enabled} schedule={s.telegram_backup_schedule} "
        f"retention={s.telegram_backup_retention_days} ({TELEGRAM_BACKUP_TZ})",
    )
    return _telegram_backup_settings_out(s)


@app.post("/api/settings/telegram-backup/run")
def run_telegram_backup_now(_auth: str = Depends(require_admin), db: Session = Depends(get_db)):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        raise HTTPException(status_code=400, detail="Telegram не настроен в .env")
    s = get_panel_settings(db)
    try:
        with _backup_worker_lock:
            path = create_and_send_telegram_backup(
                retention_days=int(s.telegram_backup_retention_days or 7)
            )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Не удалось отправить бэкап: {exc}") from exc
    notify_panel_change(_auth, "ручной Telegram-бэкап", f"файл: {path.name}")
    return {"ok": True, "file": path.name}


@app.post("/api/settings/vless/restart-done", response_model=VlessSettingsOut)
def vless_singbox_restart_done(_auth: str = Depends(require_admin), db: Session = Depends(get_db)):
    """Fallback-кнопка: вручную триггернуть авто-рестарт сервисов VLESS и пересборку цепочки."""
    s = get_panel_settings(db)
    if not s.vless_enabled:
        raise HTTPException(status_code=400, detail="Цепочка VLESS выключена")
    ok, msg = restart_vless_runtime_services()
    if not ok:
        raise HTTPException(status_code=500, detail=f"Авто-рестарт сервисов не выполнен: {msg}")
    s.vless_singbox_restart_pending = False
    db.commit()
    db.refresh(s)
    sync_proxy_config(db)
    return _vless_settings_out(s)


@app.get("/api/users", response_model=UsersPageOut)
def list_users(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=20),
    q: str = Query("", max_length=200),
    sort_by: str = Query("id", max_length=32),
    sort_dir: str = Query("asc", pattern="^(asc|desc)$"),
    _auth: str = Depends(require_auth),
    db: Session = Depends(get_db),
):
    """Список пользователей с пагинацией (не более `per_page` записей, по умолчанию 20)."""
    if per_page > 20:
        per_page = 20
    q_clean = q.strip()
    scope_prefix = auth_username_prefix(_auth)
    now = datetime.now(timezone.utc)
    online_usernames = fetch_online_usernames(db, now)
    stmt = select(ProxyUser).order_by(*users_list_order_clauses(sort_by, sort_dir, now=now))
    count_stmt = select(func.count()).select_from(ProxyUser)
    if scope_prefix:
        scope_filt = _username_prefix_filter(scope_prefix)
        stmt = stmt.where(scope_filt)
        count_stmt = count_stmt.where(scope_filt)
    if q_clean:
        esc = q_clean.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{esc}%"
        filt = ProxyUser.username.like(pattern, escape="\\")
        stmt = stmt.where(filt)
        count_stmt = count_stmt.where(filt)
    total = int(db.scalar(count_stmt) or 0)
    if online_usernames:
        online_stmt = (
            select(func.count())
            .select_from(ProxyUser)
            .where(ProxyUser.username.in_(sorted(online_usernames)))
        )
        if scope_prefix:
            online_stmt = online_stmt.where(_username_prefix_filter(scope_prefix))
        online_total = int(db.scalar(online_stmt) or 0)
    else:
        online_total = 0
    total_pages = max(1, (total + per_page - 1) // per_page) if total else 1
    if page > total_pages:
        page = total_pages
    offset = (page - 1) * per_page
    users = db.scalars(stmt.offset(offset).limit(per_page)).all()
    return UsersPageOut(
        items=[user_to_out(u, now=now, is_online=(u.username in online_usernames)) for u in users],
        total=total,
        page=page,
        per_page=per_page,
        online_total=online_total,
    )


@app.get("/api/connections", response_model=ConnectionsPageOut)
def list_connections(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=50),
    q: str = Query("", max_length=200),
    sort_by: str = Query("connections_total", max_length=32),
    sort_dir: str = Query("desc", pattern="^(asc|desc)$"),
    _auth: str = Depends(require_auth),
    db: Session = Depends(get_db),
):
    q_clean = q.strip()
    scope_prefix = auth_username_prefix(_auth)
    now = datetime.now(timezone.utc)
    online_usernames = fetch_online_usernames(db, now)
    stmt = select(ProxyUser).order_by(*connections_list_order_clauses(sort_by, sort_dir, now=now))
    count_stmt = select(func.count()).select_from(ProxyUser)
    if scope_prefix:
        scope_filt = _username_prefix_filter(scope_prefix)
        stmt = stmt.where(scope_filt)
        count_stmt = count_stmt.where(scope_filt)
    if q_clean:
        esc = q_clean.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{esc}%"
        filt = ProxyUser.username.like(pattern, escape="\\")
        stmt = stmt.where(filt)
        count_stmt = count_stmt.where(filt)
    total = int(db.scalar(count_stmt) or 0)
    total_pages = max(1, (total + per_page - 1) // per_page) if total else 1
    if page > total_pages:
        page = total_pages
    offset = (page - 1) * per_page
    users = db.scalars(stmt.offset(offset).limit(per_page)).all()
    return ConnectionsPageOut(
        totals=aggregate_connection_totals(db, username_prefix=scope_prefix),
        items=[
            connection_user_to_out(u, now=now, is_online=(u.username in online_usernames)) for u in users
        ],
        total=total,
        page=page,
        per_page=per_page,
    )


@app.get("/api/users/chart-options", response_model=list[UserChartOptionOut])
def list_users_chart_options(_auth: str = Depends(require_auth), db: Session = Depends(get_db)):
    stmt = select(ProxyUser.id, ProxyUser.username).order_by(ProxyUser.id.asc())
    scope_prefix = auth_username_prefix(_auth)
    if scope_prefix:
        stmt = stmt.where(_username_prefix_filter(scope_prefix))
    rows = db.execute(stmt).all()
    return [UserChartOptionOut(id=i, username=username) for i, username in rows]


def _bytes_to_gib_str(n: int | None) -> str:
    """ГиБ (1024³ байт) в виде строки для CSV. Пусто только если лимит не задан (None)."""
    if n is None:
        return ""
    gib = n / (1024**3)
    s = f"{gib:.6f}".rstrip("0").rstrip(".")
    return s or "0"


def _format_protocol_connections_label(tcp: int, ips: int) -> str:
    return f"{tcp} TCP · {ips} IP"


def _client_public_hosts(request: Request) -> tuple[str, str]:
    host_value = PROXY_PUBLIC_HOST
    if host_value == "auto":
        forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        host_value = forwarded_host or request.url.hostname or "127.0.0.1"
        host_value = host_value.split(":")[0]
    mtproto_host = MTPROTO_PUBLIC_HOST or detect_public_ip() or host_value
    return host_value, mtproto_host


def _user_http_proxy_url(host: str, username: str, password: str) -> str:
    return f"http://{quote(username, safe='')}:{quote(password, safe='')}@{host}:{PROXY_PUBLIC_HTTP_PORT}"


def _user_tg_mtproto_link(mtproto_host: str, secret: str) -> str:
    return (
        f"tg://proxy?server={quote(mtproto_host)}&port={quote(str(MTPROTO_PUBLIC_PORT))}"
        f"&secret={quote(secret)}"
    )


@app.get("/api/users/report")
def export_users_report(_auth: str = Depends(require_auth), db: Session = Depends(get_db)):
    stmt = select(ProxyUser).order_by(ProxyUser.id.asc())
    scope_prefix = auth_username_prefix(_auth)
    if scope_prefix:
        stmt = stmt.where(_username_prefix_filter(scope_prefix))
    users = db.scalars(stmt).all()
    now = datetime.now(timezone.utc)
    online_usernames = fetch_online_usernames(db, now)
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(
        [
            "ID",
            "Логин",
            "Пароль",
            "HTTP",
            "MTProto",
            "Входящий_ГБ",
            "Исходящий_ГБ",
            "Всего_ГБ",
            "Запросов",
            "Подключ_HTTP",
            "Подключ_MTProto",
            "Подключ_всего",
            "Онлайн",
            "Был_онлайн_UTC",
            "Создан_UTC",
            "Действует_до_UTC",
            "Лимит_ГБ",
            "Доступ",
        ]
    )
    for u in users:
        row = user_to_out(u, now=now, is_online=(u.username in online_usernames))
        writer.writerow(
            [
                row.id,
                row.username,
                row.password,
                "да" if row.allow_http else "нет",
                "да" if row.allow_mtproto else "нет",
                _bytes_to_gib_str(row.traffic_in_bytes),
                _bytes_to_gib_str(row.traffic_out_bytes),
                _bytes_to_gib_str(row.traffic_bytes),
                row.requests_count,
                row.connections_http,
                _format_protocol_connections_label(row.connections_http, row.connections_http_ips),
                _format_protocol_connections_label(row.connections_mtproto, row.connections_mtproto_ips),
                _format_protocol_connections_label(row.connections_total, row.connections_total_ips),
                "да" if row.is_online else "нет",
                row.last_online_at.isoformat() if row.last_online_at else "",
                row.created_at.isoformat() if row.created_at else "",
                row.expires_at.isoformat() if row.expires_at else "",
                _bytes_to_gib_str(row.traffic_limit_bytes),
                "да" if row.access_allowed else "нет",
            ]
        )
    body = "\ufeff" + buffer.getvalue()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"proxy-users-report-{ts}.csv"
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/users/report-links")
def export_users_report_with_links(
    request: Request,
    _auth: str = Depends(require_auth),
    db: Session = Depends(get_db),
):
    """Тот же отчёт, что /api/users/report, плюс колонки с готовыми ссылками (как в панели)."""
    host_value, mtproto_host = _client_public_hosts(request)
    stmt = select(ProxyUser).order_by(ProxyUser.id.asc())
    scope_prefix = auth_username_prefix(_auth)
    if scope_prefix:
        stmt = stmt.where(_username_prefix_filter(scope_prefix))
    users = db.scalars(stmt).all()
    now = datetime.now(timezone.utc)
    online_usernames = fetch_online_usernames(db, now)
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(
        [
            "ID",
            "Логин",
            "Пароль",
            "HTTP",
            "MTProto",
            "Входящий_ГБ",
            "Исходящий_ГБ",
            "Всего_ГБ",
            "Запросов",
            "Подключ_HTTP",
            "Подключ_MTProto",
            "Подключ_всего",
            "Онлайн",
            "Был_онлайн_UTC",
            "Создан_UTC",
            "Действует_до_UTC",
            "Лимит_ГБ",
            "Доступ",
            "HTTP_ссылка",
            "TG_MTProto_ссылка",
            "TG_WEB_ссылка",
        ]
    )
    web_on = web_proxy_runtime_enabled()
    for u in users:
        row = user_to_out(u, now=now, is_online=(u.username in online_usernames))
        http_link = ""
        tg_mt = ""
        tg_web = ""
        if row.access_allowed:
            if u.allow_http:
                http_link = _user_http_proxy_url(host_value, u.username, u.password)
            if u.allow_mtproto and u.mtproto_secret:
                tg_mt = _user_tg_mtproto_link(mtproto_host, u.mtproto_secret)
            if web_on and u.allow_web and u.mtproto_secret:
                tg_web = user_web_proxy_link(u.mtproto_secret)
        writer.writerow(
            [
                row.id,
                row.username,
                row.password,
                "да" if row.allow_http else "нет",
                "да" if row.allow_mtproto else "нет",
                _bytes_to_gib_str(row.traffic_in_bytes),
                _bytes_to_gib_str(row.traffic_out_bytes),
                _bytes_to_gib_str(row.traffic_bytes),
                row.requests_count,
                row.connections_http,
                _format_protocol_connections_label(row.connections_http, row.connections_http_ips),
                _format_protocol_connections_label(row.connections_mtproto, row.connections_mtproto_ips),
                _format_protocol_connections_label(row.connections_total, row.connections_total_ips),
                "да" if row.is_online else "нет",
                row.last_online_at.isoformat() if row.last_online_at else "",
                row.created_at.isoformat() if row.created_at else "",
                row.expires_at.isoformat() if row.expires_at else "",
                _bytes_to_gib_str(row.traffic_limit_bytes),
                "да" if row.access_allowed else "нет",
                http_link,
                tg_mt,
                tg_web,
            ]
        )
    body = "\ufeff" + buffer.getvalue()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"proxy-users-report-links-{ts}.csv"
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/users", response_model=UserCreatedOut)
def create_user(payload: UserCreate, _auth: str = Depends(require_auth), db: Session = Depends(get_db)):
    scoped_username = apply_scope_to_username(_auth, payload.username)
    if not scoped_username or len(scoped_username) < 3:
        raise HTTPException(status_code=400, detail="Username too short")
    if len(scoped_username) > 64:
        raise HTTPException(status_code=400, detail="Username too long")
    assert_username_in_scope(_auth, scoped_username)
    payload = payload.model_copy(update={"username": scoped_username})
    try:
        user, password_generated = _prepare_user_row_for_create(payload, db)
    except ValueError as e:
        msg = str(e)
        if msg == "Username already exists":
            raise HTTPException(status_code=409, detail=msg) from e
        raise HTTPException(status_code=400, detail=msg) from e
    db.add(user)
    db.commit()
    db.refresh(user)
    sync_proxy_config(db)
    base = user_to_out(user)
    notify_panel_change(
        _auth,
        "создан proxy-пользователь",
        f"user: {user.username}\n"
        f"HTTP: {_format_bool_ru(user.allow_http)} · MTProto: {_format_bool_ru(user.allow_mtproto)}"
        f" · WEB: {_format_bool_ru(bool(user.allow_web))}\n"
        f"пароль: {user.password}"
        + (" (сгенерирован)" if password_generated else ""),
    )
    return UserCreatedOut(**base.model_dump(), password_generated=password_generated)


@app.get("/api/users/import-template")
def download_import_template(_auth: str = Depends(require_auth)):
    return Response(
        content=IMPORT_TEMPLATE_CSV.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="proxy-users-import-template.csv"'},
    )


@app.post("/api/users/import", response_model=ImportUsersOut)
async def import_users_csv(
    file: UploadFile = File(...),
    _auth: str = Depends(require_auth),
    db: Session = Depends(get_db),
):
    raw = await file.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="File must be UTF-8") from exc

    rows = _csv_rows_from_text(text)
    if not rows:
        raise HTTPException(status_code=400, detail="CSV is empty")

    headers = rows[0]
    col_map = _map_import_columns(headers)
    if "username" not in col_map:
        raise HTTPException(
            status_code=400,
            detail="CSV must contain a username column (username / логин)",
        )

    data_rows = rows[1:]
    if len(data_rows) > MAX_IMPORT_ROWS:
        raise HTTPException(
            status_code=400,
            detail=f"Too many rows (max {MAX_IMPORT_ROWS})",
        )

    results: list[ImportUserResult] = []
    errors: list[ImportRowError] = []
    scope_prefix = auth_username_prefix(_auth)
    taken_usernames = {
        u for u in db.scalars(select(ProxyUser.username)).all() if isinstance(u, str) and u
    }

    for i, row in enumerate(data_rows, start=2):
        if not row or not any((c or "").strip() for c in row):
            continue
        try:
            payload = _row_to_user_create(col_map, row)
            normalized_username = _normalize_import_username(payload.username)
            if scope_prefix and not normalized_username.startswith(scope_prefix):
                normalized_username = apply_scope_to_username(_auth, normalized_username)
            unique_username = _make_unique_import_username(normalized_username, taken_usernames)
            if scope_prefix and not unique_username.startswith(scope_prefix):
                raise ValueError(f"логин должен начинаться с {scope_prefix!r}")
            payload = payload.model_copy(update={"username": unique_username})
            user, password_generated = _prepare_user_row_for_create(payload, db)
        except ValueError as e:
            errors.append(ImportRowError(row=i, detail=str(e)))
            continue
        except ValidationError as e:
            err0 = e.errors()[0] if e.errors() else {}
            msg = str(err0.get("msg", e))
            errors.append(ImportRowError(row=i, detail=msg))
            continue
        db.add(user)
        db.flush()
        results.append(
            ImportUserResult(
                row=i,
                username=user.username,
                id=user.id,
                password=user.password,
                password_generated=password_generated,
            )
        )

    db.commit()
    sync_proxy_config(db)

    notify_panel_change(
        _auth,
        "импорт пользователей CSV",
        f"создано: {len(results)}\nошибок: {len(errors)}",
    )
    return ImportUsersOut(created=len(results), errors=errors, results=results)


@app.put("/api/users/{user_id}", response_model=UserOut)
def update_user(user_id: int, payload: UserUpdate, _auth: str = Depends(require_auth), db: Session = Depends(get_db)):
    user = get_scoped_proxy_user(db, user_id, _auth)
    change_summary = _summarize_user_update(user, payload)

    new_http = payload.allow_http if payload.allow_http is not None else user.allow_http
    new_mtproto = payload.allow_mtproto if payload.allow_mtproto is not None else user.allow_mtproto
    new_web = payload.allow_web if payload.allow_web is not None else bool(user.allow_web)
    validate_protocol_selection_extended(new_http, new_mtproto, new_web)

    if payload.password is not None:
        user.password = payload.password
    if payload.allow_http is not None:
        user.allow_http = payload.allow_http
    user.allow_socks5 = False
    if payload.allow_mtproto is not None:
        user.allow_mtproto = payload.allow_mtproto
        if user.allow_mtproto:
            user.mtproto_secret = sanitize_mtproto_secret(user.mtproto_secret)
    if payload.allow_web is not None:
        user.allow_web = payload.allow_web
        if user.allow_web and not (user.mtproto_secret or "").strip():
            user.mtproto_secret = generate_mtproto_secret()
    if payload.regenerate_mtproto_secret:
        user.mtproto_secret = generate_mtproto_secret()

    patch = payload.model_dump(exclude_unset=True)
    if not new_mtproto:
        user.mtproto_ad_enabled = False
        user.mtproto_ad_channel = None
        user.mtproto_ad_tag = None
    else:
        ad_fields_touched = any(k in patch for k in ("mtproto_ad_enabled", "mtproto_ad_channel", "mtproto_ad_tag"))
        if ad_fields_touched or payload.allow_mtproto is not None:
            ad_enabled = (
                payload.mtproto_ad_enabled
                if payload.mtproto_ad_enabled is not None
                else bool(user.mtproto_ad_enabled)
            )
            ad_channel = (
                payload.mtproto_ad_channel
                if "mtproto_ad_channel" in patch
                else user.mtproto_ad_channel
            )
            ad_tag = payload.mtproto_ad_tag if "mtproto_ad_tag" in patch else user.mtproto_ad_tag
            enabled, channel, tag = validate_mtproto_ad_settings(
                allow_mtproto=new_mtproto,
                ad_enabled=ad_enabled,
                ad_channel=ad_channel,
                ad_tag=ad_tag,
            )
            user.mtproto_ad_enabled = enabled
            user.mtproto_ad_channel = channel
            user.mtproto_ad_tag = tag

    if "expires_at" in patch:
        if patch["expires_at"] is not None:
            exp = patch["expires_at"]
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp <= datetime.now(timezone.utc):
                raise HTTPException(status_code=400, detail="expires_at must be in the future")
        user.expires_at = patch["expires_at"]
    if "traffic_limit_bytes" in patch:
        user.traffic_limit_bytes = patch["traffic_limit_bytes"]

    db.commit()
    db.refresh(user)
    sync_proxy_config(db)
    notify_panel_change(
        _auth,
        "изменён proxy-пользователь",
        f"user: {user.username} (id {user.id})\n{change_summary}",
    )
    return user_to_out(user)


@app.delete("/api/users/{user_id}")
def delete_user(user_id: int, _auth: str = Depends(require_admin), db: Session = Depends(get_db)):
    user = get_scoped_proxy_user(db, user_id, _auth)
    uname = user.username
    uid = user.id
    db.execute(delete(ProxyActiveSession).where(ProxyActiveSession.username == user.username))
    db.delete(user)
    db.commit()
    sync_proxy_config(db)
    notify_panel_change(_auth, "удалён proxy-пользователь", f"user: {uname} (id {uid})")
    return {"status": "deleted"}


@app.post("/api/backup")
def backup_users(_auth: str = Depends(require_admin)):
    if _sqlite_database_path() is None:
        raise HTTPException(
            status_code=501,
            detail="Резервная копия файла БД поддерживается только для SQLite (DATABASE_URL=sqlite:...)",
        )
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    file_path = BACKUP_DIR / f"panel-backup-{ts}.db"
    try:
        _sqlite_backup_file(file_path)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return FileResponse(
        path=str(file_path),
        media_type="application/x-sqlite3",
        filename=file_path.name,
    )


@app.post("/api/restore")
async def restore_users(file: UploadFile = File(...), _auth: str = Depends(require_admin)):
    data = await file.read()
    if len(data) >= 15 and data.startswith(b"SQLite format 3"):
        dest = _sqlite_database_path()
        if dest is None:
            raise HTTPException(
                status_code=501,
                detail="Восстановление из файла БД доступно только при SQLite (DATABASE_URL=sqlite:...)",
            )
        fd, tmp_path = tempfile.mkstemp(suffix=".db")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            probe = sqlite3.connect(tmp_path)
            try:
                probe.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='proxy_users'"
                )
            finally:
                probe.close()
        except sqlite3.Error as exc:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise HTTPException(status_code=400, detail=f"Некорректный SQLite: {exc}") from exc
        try:
            engine.dispose()
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tmp_path, dest)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        init_db()
        with SessionLocal() as session:
            normalize_mtproto_secrets(session)
            sync_proxy_config(session)
        notify_panel_change(_auth, "restore БД", "формат: sqlite")
        return {"status": "restored", "format": "sqlite"}

    try:
        text = data.decode("utf-8")
        payload = json.loads(text)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Неверный JSON: {exc}") from exc

    if not isinstance(payload, dict) or "users" not in payload or not isinstance(payload["users"], list):
        raise HTTPException(status_code=400, detail="Неверный формат legacy JSON backup")

    with SessionLocal() as db:
        db.execute(delete(ProxyUser))
        for item in payload["users"]:
            if not isinstance(item, dict):
                continue
            username = str(item.get("username", "")).strip()
            password = str(item.get("password", ""))
            allow_http = bool(item.get("allow_http", False))
            allow_mtproto = bool(item.get("allow_mtproto", False))
            allow_web = bool(item.get("allow_web", allow_mtproto))
            if not username or ":" in username or "|" in username or " " in username:
                continue
            if ":" in password or "|" in password:
                continue
            if not allow_http and not allow_mtproto and not allow_web:
                continue
            expires_raw = item.get("expires_at")
            expires_at = datetime.fromisoformat(str(expires_raw)) if expires_raw else None
            tlim = item.get("traffic_limit_bytes")
            traffic_limit_bytes = int(tlim) if tlim is not None else None

            user = ProxyUser(
                username=username,
                password=password,
                allow_http=allow_http,
                allow_socks5=False,
                allow_mtproto=allow_mtproto,
                allow_web=allow_web,
                mtproto_secret=(
                    restore_mtproto_secret(
                        str(item.get("mtproto_secret") or ""),
                        str(item.get("mtproto_link") or item.get("tg_mtproto") or item.get("tg_mtproto_link") or ""),
                    )
                    if (allow_mtproto or allow_web)
                    else None
                ),
                traffic_in_bytes=int(item.get("traffic_in_bytes", 0)),
                traffic_out_bytes=int(item.get("traffic_out_bytes", 0)),
                traffic_bytes=int(item.get("traffic_bytes", 0)),
                requests_count=int(item.get("requests_count", 0)),
                first_connection_at=(
                    datetime.fromisoformat(str(item["first_connection_at"]))
                    if item.get("first_connection_at")
                    else None
                ),
                last_online_at=(
                    datetime.fromisoformat(str(item["last_online_at"]))
                    if item.get("last_online_at")
                    else None
                ),
                online_window_started_at=(
                    datetime.fromisoformat(str(item["online_window_started_at"]))
                    if item.get("online_window_started_at")
                    else (
                        datetime.fromisoformat(str(item["last_online_at"]))
                        if item.get("last_online_at")
                        else None
                    )
                ),
                created_at=datetime.fromisoformat(item.get("created_at")) if item.get("created_at") else datetime.now(timezone.utc),
                expires_at=expires_at,
                traffic_limit_bytes=traffic_limit_bytes,
                mtproto_ad_enabled=bool(item.get("mtproto_ad_enabled", False)),
                mtproto_ad_channel=(
                    str(item["mtproto_ad_channel"]).strip() or None if item.get("mtproto_ad_channel") else None
                ),
                mtproto_ad_tag=(
                    str(item["mtproto_ad_tag"]).strip().lower() or None if item.get("mtproto_ad_tag") else None
                ),
            )
            if user.first_connection_at is None and (user.traffic_bytes > 0 or user.requests_count > 0):
                user.first_connection_at = user.created_at
            db.add(user)
        db.commit()
    with SessionLocal() as session:
        sync_proxy_config(session)
    notify_panel_change(_auth, "restore БД", "формат: json")
    return {"status": "restored", "format": "json"}


@app.get("/api/traffic/summary", response_model=TrafficSummaryOut)
def traffic_summary(_auth: str = Depends(require_admin), db: Session = Depends(get_db)):
    """Суммарный трафик всех пользователей: за всё время и за текущий календарный месяц (UTC)."""
    return build_traffic_summary(db, username_prefix=auth_username_prefix(_auth))


@app.get("/api/traffic/samples", response_model=list[TrafficSeriesPoint])
def traffic_samples(
    user_id: int | None = None,
    minutes: int = 180,
    _auth: str = Depends(require_admin),
    db: Session = Depends(get_db),
):
    minutes = max(10, min(minutes, 24 * 60))
    threshold = datetime.now(timezone.utc).timestamp() - minutes * 60
    threshold_dt = datetime.fromtimestamp(threshold, timezone.utc)
    scope_prefix = auth_username_prefix(_auth)
    if user_id is None:
        if scope_prefix:
            # Global aggregate samples are admin-wide; scoped operators only see per-user charts.
            return []
        rows = db.scalars(
            select(TrafficSample)
            .where(TrafficSample.user_id.is_(None), TrafficSample.captured_at >= threshold_dt)
            .order_by(TrafficSample.captured_at.asc())
        ).all()
    else:
        get_scoped_proxy_user(db, user_id, _auth)
        rows = db.scalars(
            select(TrafficSample)
            .where(TrafficSample.user_id == user_id, TrafficSample.captured_at >= threshold_dt)
            .order_by(TrafficSample.captured_at.asc())
        ).all()
    return [
        TrafficSeriesPoint(
            captured_at=row.captured_at,
            traffic_in_bytes=row.traffic_in_bytes,
            traffic_out_bytes=row.traffic_out_bytes,
            traffic_bytes=row.traffic_bytes,
        )
        for row in rows
    ]
