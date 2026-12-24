"""Update Cloudflare A records to this host's public IP when the panel starts."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CF_API = "https://api.cloudflare.com/client/v4"
DEFAULT_TTL = 60
DETECT_URLS = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
)
START_ATTEMPTS = 5

log = logging.getLogger("proxy.panel.cloudflare")


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def cloudflare_token() -> str:
    return _env("CLOUDFLARE_API_TOKEN") or _env("CF_API_TOKEN")


def dns_ttl() -> int:
    raw = _env("CLOUDFLARE_DNS_TTL", str(DEFAULT_TTL)) or str(DEFAULT_TTL)
    try:
        ttl = int(raw)
    except ValueError:
        ttl = DEFAULT_TTL
    if ttl == 1:
        return 1
    return max(60, min(ttl, 86400))


def dns_proxied() -> bool:
    return _truthy(_env("CLOUDFLARE_DNS_PROXIED", "false"))


def _is_hostname(value: str) -> bool:
    host = value.strip().lower().rstrip(".")
    if not host or host == "auto" or "." not in host:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return True


def configured_dns_names() -> list[str]:
    explicit = _env("CLOUDFLARE_DNS_RECORDS")
    raw_names: list[str] = []
    if explicit:
        raw_names.extend(part.strip() for part in explicit.split(","))
    else:
        for key in ("PROXY_PUBLIC_HOST", "MTPROTO_PUBLIC_HOST", "WEB_PROXY_PUBLIC_HOST"):
            raw_names.append(_env(key))
    names: list[str] = []
    seen: set[str] = set()
    for raw in raw_names:
        host = raw.strip().lower().rstrip(".")
        if not _is_hostname(host) or host in seen:
            continue
        seen.add(host)
        names.append(host)
    return names


def detect_public_ipv4(timeout: float = 5.0) -> str | None:
    for url in DETECT_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "brathe-proxy-ddns/1"})
            with urllib.request.urlopen(req, timeout=timeout) as response:
                value = response.read().decode("utf-8", "replace").strip()
            ip = ipaddress.ip_address(value)
            if ip.version == 4:
                return str(ip)
        except Exception:
            continue
    return None


def _cf_request(method: str, path: str, token: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        CF_API + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "brathe-proxy-ddns/1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"Cloudflare HTTP {exc.code}: {detail[:400]}") from exc
    parsed = json.loads(body) if body else {}
    if not parsed.get("success", False):
        raise RuntimeError(f"Cloudflare API error: {parsed.get('errors') or body[:400]}")
    return parsed


def resolve_zone_id(hostname: str, token: str, zone_id: str = "") -> str:
    if zone_id:
        return zone_id
    labels = hostname.split(".")
    for index in range(0, max(0, len(labels) - 1)):
        zone_name = ".".join(labels[index:])
        query = urllib.parse.urlencode({"name": zone_name, "status": "active", "per_page": 5})
        parsed = _cf_request("GET", f"/zones?{query}", token)
        results = parsed.get("result") or []
        if results:
            found = str(results[0].get("id") or "")
            if found:
                return found
    raise RuntimeError(f"Cloudflare zone not found for {hostname}")


def _list_a_records(zone_id: str, hostname: str, token: str) -> list[dict]:
    query = urllib.parse.urlencode({"type": "A", "name": hostname, "per_page": 20})
    parsed = _cf_request("GET", f"/zones/{zone_id}/dns_records?{query}", token)
    return list(parsed.get("result") or [])


def upsert_a_record(
    hostname: str,
    ip: str,
    token: str,
    *,
    zone_id: str = "",
    ttl: int = DEFAULT_TTL,
    proxied: bool = False,
) -> str:
    zone = resolve_zone_id(hostname, token, zone_id)
    records = _list_a_records(zone, hostname, token)
    payload = {
        "type": "A",
        "name": hostname,
        "content": ip,
        "ttl": 1 if proxied else ttl,
        "proxied": proxied,
    }
    if not records:
        _cf_request("POST", f"/zones/{zone}/dns_records", token, payload)
        return "created"
    record = records[0]
    same_ip = str(record.get("content") or "") == ip
    same_ttl = int(record.get("ttl") or 0) == payload["ttl"]
    same_proxied = bool(record.get("proxied")) == proxied
    if same_ip and same_ttl and same_proxied:
        return "unchanged"
    record_id = str(record.get("id") or "")
    if not record_id:
        raise RuntimeError(f"Cloudflare A record for {hostname} has no id")
    _cf_request("PATCH", f"/zones/{zone}/dns_records/{record_id}", token, payload)
    return "updated"


def sync_cloudflare_dns() -> None:
    token = cloudflare_token()
    if not token:
        return
    names = configured_dns_names()
    if not names:
        log.warning("Cloudflare DNS update skipped: no hostname in env")
        return
    ttl = dns_ttl()
    proxied = dns_proxied()
    if proxied and ttl != 1:
        log.warning("Cloudflare proxied records ignore custom TTL; using automatic TTL")
        ttl = 1
    zone_id = _env("CLOUDFLARE_ZONE_ID")
    last_error = "public IP not detected"
    ip = None
    for attempt in range(1, START_ATTEMPTS + 1):
        ip = detect_public_ipv4()
        if ip:
            break
        last_error = "public IP not detected"
        time.sleep(min(2 * attempt, 8))
    if not ip:
        log.warning("Cloudflare DNS update failed: %s", last_error)
        return
    for hostname in names:
        updated = False
        for attempt in range(1, START_ATTEMPTS + 1):
            try:
                action = upsert_a_record(
                    hostname,
                    ip,
                    token,
                    zone_id=zone_id,
                    ttl=ttl,
                    proxied=proxied,
                )
                log.info(
                    "Cloudflare DNS %s: %s -> %s ttl=%s proxied=%s",
                    action,
                    hostname,
                    ip,
                    1 if proxied else ttl,
                    proxied,
                )
                updated = True
                break
            except Exception as exc:
                last_error = str(exc)
                log.warning(
                    "Cloudflare DNS update attempt %s/%s for %s failed: %s",
                    attempt,
                    START_ATTEMPTS,
                    hostname,
                    last_error,
                )
                time.sleep(min(2 * attempt, 8))
        if not updated:
            log.warning("Cloudflare DNS update gave up for %s: %s", hostname, last_error)


def start_cloudflare_dns_updater() -> None:
    if not cloudflare_token():
        return
    threading.Thread(target=sync_cloudflare_dns, name="cloudflare-dns", daemon=True).start()
