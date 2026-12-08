"""Парсинг vless:// / подписок и генерация конфигурации sing-box (SOCKS in → VLESS out)."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import uuid as uuid_lib
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse


# Предпочтительные теги Xray-пресетов в подписке (как в burstObservatory / fallbackTag).
_XRAY_PRESET_PRIORITY = (
    "preset-reality-tcp",
    "preset-reality-grpc",
    "preset-grpc",
    "preset-ws",
    "preset-reality-xhttp",
    "preset-xhttp",
)

_VLESS_LINE_RE = re.compile(r"vless://[^\s<>\"']+", re.IGNORECASE)


def _flatten_params(qs: dict[str, list[str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, vals in qs.items():
        if vals:
            out[k.lower()] = unquote(vals[0]).strip()
    return out


def _normalize_uuid(raw: str) -> str:
    s = (raw or "").strip()
    try:
        return str(uuid_lib.UUID(s))
    except ValueError as e:
        raise ValueError("Неверный UUID в ссылке") from e


def parse_vless_url(raw: str) -> dict[str, Any]:
    raw = (raw or "").strip()
    if not raw.startswith("vless://"):
        raise ValueError("Ссылка должна начинаться с vless://")
    u = urlparse(raw)
    if u.scheme != "vless":
        raise ValueError("Неверная схема URL")
    if not u.hostname:
        raise ValueError("Не указан хост")
    uuid = _normalize_uuid(unquote(u.username or ""))
    try:
        port = u.port or 443
    except ValueError as e:
        raise ValueError("Неверный порт в ссылке VLESS") from e
    if port < 1 or port > 65535:
        raise ValueError("Порт должен быть в диапазоне 1..65535")
    server = u.hostname.strip("[]")
    if not server:
        raise ValueError("Не указан хост")
    params = _flatten_params(parse_qs(u.query))
    fragment = unquote(u.fragment) if u.fragment else ""
    return {
        "uuid": uuid,
        "server": server,
        "port": port,
        "params": params,
        "remark": fragment,
    }


def _bool_param(p: dict[str, str], key: str) -> bool:
    v = (p.get(key) or "").lower()
    return v in ("1", "true", "yes", "on")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _singbox_log_level() -> str:
    return (os.environ.get("SINGBOX_LOG_LEVEL") or "warn").strip().lower()


def _normalize_network(raw: str) -> str:
    s = (raw or "tcp").strip().lower()
    aliases = {
        "h2": "http",
        "http2": "http",
        "gun": "grpc",
    }
    s = aliases.get(s, s)
    if s in ("tcp", "ws", "grpc", "httpupgrade", "http"):
        return s
    raise ValueError(f"Неподдерживаемый transport type: {raw}")


def _normalize_security(raw: str) -> str:
    s = (raw or "none").strip().lower()
    if s in ("none", "tls", "reality"):
        return s
    if s in ("xtls",):
        # Для sing-box в клиентском VLESS это обычный TLS-контур.
        return "tls"
    raise ValueError(f"Неподдерживаемый security: {raw}")


def _normalize_vless_flow(raw: str) -> str:
    """Xray в ссылках иногда даёт xtls-rprx-vision-udp443 — sing-box это не понимает."""
    s = (raw or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low in ("none", "null", "-", "off", "plain"):
        return ""
    if low.startswith("xtls-rprx-vision"):
        return "xtls-rprx-vision"
    return s


def _dns_block_for_remote() -> dict[str, Any]:
    """Явный DNS для исходящего VLESS: в Docker часто ломается резолв домена узла (IPv6/резолвер)."""
    return {
        "servers": [
            {
                "type": "udp",
                "tag": "dns-remote",
                "server": "8.8.8.8",
                "server_port": 53,
            }
        ],
        "strategy": "prefer_ipv4",
        "final": "dns-remote",
    }


def _urltest_probe_url() -> str:
    return (os.environ.get("VLESS_URLTEST_URL") or "https://www.gstatic.com/generate_204").strip()


def _urltest_interval() -> str:
    return (os.environ.get("VLESS_URLTEST_INTERVAL") or "3m").strip() or "3m"


def build_vless_outbound(parsed: dict[str, Any], tag: str) -> dict[str, Any]:
    """Собирает один outbound type=vless для sing-box из результата parse_vless_url / кэша."""
    p = parsed["params"] if isinstance(parsed.get("params"), dict) else {}
    # params мог прийти из JSON-кэша как обычный dict
    params = {str(k).lower(): str(v) for k, v in p.items()}
    server = str(parsed["server"]).strip()
    port = int(parsed["port"])
    uuid = _normalize_uuid(str(parsed["uuid"]))
    net = _normalize_network(params.get("type") or "tcp")
    security = _normalize_security(params.get("security") or "none")

    flow = _normalize_vless_flow(params.get("flow") or "")
    if flow and security == "none":
        raise ValueError("Параметр flow требует security=tls или security=reality")

    outbound: dict[str, Any] = {
        "type": "vless",
        "tag": tag,
        "server": server,
        "server_port": port,
        "uuid": uuid,
    }
    if flow:
        outbound["flow"] = flow
    if not _is_ip(server):
        outbound["domain_resolver"] = {
            "server": "dns-remote",
            "strategy": "prefer_ipv4",
        }
    if security in ("tls", "reality"):
        tls: dict[str, Any] = {"enabled": True}
        sni = (params.get("sni") or params.get("peer") or "").strip()
        if not sni and not _is_ip(server):
            sni = server
        if sni:
            tls["server_name"] = sni
        alpn_raw = (params.get("alpn") or "").strip()
        if alpn_raw:
            tls["alpn"] = [x.strip() for x in unquote(alpn_raw).split(",") if x.strip()]
        if _bool_param(params, "allowinsecure") or _bool_param(params, "insecure"):
            tls["insecure"] = True
        if security == "reality":
            fp = (params.get("fp") or params.get("fingerprint") or "chrome").strip()
            tls["utls"] = {"enabled": True, "fingerprint": fp}
            tls["reality"] = {"enabled": True}
            pbk = params.get("pbk") or params.get("publickey")
            if not pbk:
                raise ValueError("Для REALITY в ссылке нужен параметр pbk (public key)")
            tls["reality"]["public_key"] = pbk
            sid = (params.get("sid") or params.get("shortid") or "").strip()
            if sid:
                tls["reality"]["short_id"] = sid
            if not tls.get("server_name"):
                raise ValueError("Для REALITY нужен sni/peer (или доменное имя в host)")
        else:
            fp = params.get("fp") or params.get("fingerprint")
            if fp:
                tls["utls"] = {"enabled": True, "fingerprint": fp}
        outbound["tls"] = tls
    if net == "tcp":
        outbound["network"] = "tcp"
    if not flow:
        outbound["packet_encoding"] = ""
    if security == "reality" and net == "tcp":
        outbound["connect_timeout"] = "20s"
    if net == "ws":
        path = (params.get("path") or "/").strip() or "/"
        if not path.startswith("/"):
            path = "/" + path
        host_hdr = params.get("host") or server
        outbound["transport"] = {
            "type": "ws",
            "path": path,
            "headers": {"Host": host_hdr},
        }
    elif net == "grpc":
        svc = params.get("servicename") or params.get("serviceName") or "GunService"
        outbound["transport"] = {"type": "grpc", "service_name": svc}
    elif net == "httpupgrade":
        path = (params.get("path") or "/").strip() or "/"
        if not path.startswith("/"):
            path = "/" + path
        host_hdr = params.get("host") or server
        outbound["transport"] = {
            "type": "httpupgrade",
            "host": host_hdr,
            "path": path,
            "headers": {},
        }
    elif net == "http":
        path = (params.get("path") or "/").strip() or "/"
        if not path.startswith("/"):
            path = "/" + path
        host_hdr = params.get("host") or server
        outbound["transport"] = {
            "type": "http",
            "path": path,
            "host": [host_hdr] if host_hdr else [],
            "headers": {},
        }
    return outbound


def _needs_remote_dns(nodes: list[dict[str, Any]]) -> bool:
    for n in nodes:
        server = str(n.get("server") or "")
        if server and not _is_ip(server):
            return True
    return False


def build_singbox_config_nodes(nodes: list[dict[str, Any]] | None, *, enabled: bool) -> str:
    """
    SOCKS 0.0.0.0:1080 → один VLESS или urltest (leastPing) по нескольким узлам.
    Тег цепочки всегда vless-out (совместимость с пробой/3proxy).
    """
    inbound = {
        "type": "socks",
        "tag": "socks-in",
        "listen": "0.0.0.0",
        "listen_port": 1080,
    }
    if not enabled or not nodes:
        cfg: dict[str, Any] = {
            "log": {"level": _singbox_log_level()},
            "inbounds": [inbound],
            "outbounds": [{"type": "direct", "tag": "direct"}],
            "route": {"final": "direct"},
        }
        return json.dumps(cfg, indent=2, ensure_ascii=False)

    cleaned: list[dict[str, Any]] = []
    for n in nodes:
        if not isinstance(n, dict):
            continue
        # Проверка сборки outbound заранее
        build_vless_outbound(n, tag="__probe__")
        cleaned.append(n)
    if not cleaned:
        raise ValueError("Нет поддерживаемых VLESS-узлов")

    outbounds: list[dict[str, Any]] = []
    if len(cleaned) == 1:
        outbounds.append(build_vless_outbound(cleaned[0], tag="vless-out"))
        route: dict[str, Any] = {
            "final": "vless-out",
            "auto_detect_interface": True,
        }
    else:
        member_tags: list[str] = []
        for i, node in enumerate(cleaned):
            tag = f"vless-node-{i}"
            member_tags.append(tag)
            outbounds.append(build_vless_outbound(node, tag=tag))
        # urltest ≈ leastPing / observatory: выбирает узел с наименьшим RTT.
        outbounds.append(
            {
                "type": "urltest",
                "tag": "vless-out",
                "outbounds": member_tags,
                "url": _urltest_probe_url(),
                "interval": _urltest_interval(),
                "tolerance": 50,
                "interrupt_exist_connections": False,
            }
        )
        route = {
            "final": "vless-out",
            "auto_detect_interface": True,
        }

    outbounds.append({"type": "direct", "tag": "direct"})
    if _needs_remote_dns(cleaned):
        route["default_domain_resolver"] = {
            "server": "dns-remote",
            "strategy": "prefer_ipv4",
        }

    cfg = {
        "log": {"level": _singbox_log_level()},
        "inbounds": [inbound],
        "outbounds": outbounds,
        "route": route,
    }
    if _needs_remote_dns(cleaned):
        cfg["dns"] = _dns_block_for_remote()
    return json.dumps(cfg, indent=2, ensure_ascii=False)


def build_singbox_config(parsed: dict[str, Any] | None, *, enabled: bool) -> str:
    """Генерирует JSON sing-box: SOCKS 0.0.0.0:1080 → VLESS или direct (один узел)."""
    nodes = [parsed] if enabled and parsed else None
    return build_singbox_config_nodes(nodes, enabled=enabled)


def singbox_config_direct_only() -> str:
    return build_singbox_config(None, enabled=False)


def _try_b64_decode_text(raw: str) -> str | None:
    s = "".join(raw.split())
    if not s:
        return None
    pad = "=" * ((4 - len(s) % 4) % 4)
    try:
        decoded = base64.b64decode(s + pad, validate=False)
    except Exception:
        return None
    try:
        text = decoded.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text.strip():
        return None
    return text


def _parsed_from_xray_vless_outbound(ob: dict[str, Any], remark: str) -> dict[str, Any] | None:
    """Xray outbound protocol=vless → внутренний parsed-узел. None если transport не поддерживаем."""
    if (ob.get("protocol") or ob.get("type") or "").lower() != "vless":
        return None
    settings = ob.get("settings") if isinstance(ob.get("settings"), dict) else {}
    vnext = settings.get("vnext") if isinstance(settings, dict) else None
    if not isinstance(vnext, list) or not vnext:
        return None
    vn = vnext[0] if isinstance(vnext[0], dict) else None
    if not vn:
        return None
    server = str(vn.get("address") or "").strip()
    try:
        port = int(vn.get("port") or 443)
    except (TypeError, ValueError):
        return None
    users = vn.get("users") if isinstance(vn.get("users"), list) else []
    if not users or not isinstance(users[0], dict):
        return None
    user = users[0]
    try:
        uuid = _normalize_uuid(str(user.get("id") or ""))
    except ValueError:
        return None

    stream = ob.get("streamSettings") if isinstance(ob.get("streamSettings"), dict) else {}
    network = str(stream.get("network") or "tcp").strip().lower()
    # xhttp / splithttp пока не собираем в sing-box-конфиг панели
    if network in ("xhttp", "splithttp", "hysteria", "quic"):
        return None
    try:
        network = _normalize_network(network)
    except ValueError:
        return None

    security = str(stream.get("security") or "none").strip().lower()
    if security in ("", "none", "0"):
        security = "none"
    elif security in ("tls", "reality"):
        pass
    elif security == "xtls":
        security = "tls"
    else:
        return None

    params: dict[str, str] = {"type": network, "security": security}
    flow = _normalize_vless_flow(str(user.get("flow") or ""))
    if flow:
        params["flow"] = flow

    if security == "reality":
        reality = stream.get("realitySettings") if isinstance(stream.get("realitySettings"), dict) else {}
        pbk = reality.get("publicKey") or reality.get("public_key")
        if not pbk:
            return None
        params["pbk"] = str(pbk)
        sid = reality.get("shortId") or reality.get("short_id")
        if isinstance(sid, list) and sid:
            sid = sid[0]
        if sid:
            params["sid"] = str(sid)
        sni = reality.get("serverName") or reality.get("server_name")
        if not sni:
            names = reality.get("serverNames") or reality.get("server_names")
            if isinstance(names, list) and names:
                sni = names[0]
        if sni:
            params["sni"] = str(sni)
        fp = reality.get("fingerprint") or reality.get("fp") or "chrome"
        params["fp"] = str(fp)
    elif security == "tls":
        tls = stream.get("tlsSettings") if isinstance(stream.get("tlsSettings"), dict) else {}
        sni = tls.get("serverName") or tls.get("server_name")
        if sni:
            params["sni"] = str(sni)
        fp = tls.get("fingerprint") or "chrome"
        if fp:
            params["fp"] = str(fp)
        alpn = tls.get("alpn")
        if isinstance(alpn, list) and alpn:
            params["alpn"] = ",".join(str(x) for x in alpn)

    if network == "ws":
        ws = stream.get("wsSettings") if isinstance(stream.get("wsSettings"), dict) else {}
        path = ws.get("path") or "/"
        params["path"] = str(path)
        host = (ws.get("headers") or {}).get("Host") if isinstance(ws.get("headers"), dict) else None
        if host:
            params["host"] = str(host)
    elif network == "grpc":
        grpc = stream.get("grpcSettings") if isinstance(stream.get("grpcSettings"), dict) else {}
        svc = grpc.get("serviceName") or grpc.get("service_name") or "GunService"
        params["serviceName"] = str(svc)
    elif network in ("http", "httpupgrade"):
        http = stream.get("httpSettings") or stream.get("httpupgradeSettings") or {}
        if isinstance(http, dict):
            path = http.get("path") or "/"
            params["path"] = str(path)
            host = http.get("host")
            if isinstance(host, list) and host:
                params["host"] = str(host[0])
            elif host:
                params["host"] = str(host)

    node = {
        "uuid": uuid,
        "server": server,
        "port": port,
        "params": params,
        "remark": remark or str(ob.get("tag") or ""),
    }
    try:
        build_vless_outbound(node, tag="__probe__")
    except ValueError:
        return None
    return node


def _pick_xray_node_outbound(cfg: dict[str, Any]) -> dict[str, Any] | None:
    """Из полного Xray-конфига локации выбирает один поддерживаемый VLESS-outbound."""
    remark = str(cfg.get("remarks") or cfg.get("remark") or "").strip()
    outs = cfg.get("outbounds") if isinstance(cfg.get("outbounds"), list) else []
    by_tag: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for ob in outs:
        if not isinstance(ob, dict):
            continue
        if (ob.get("protocol") or "").lower() != "vless":
            continue
        tag = str(ob.get("tag") or "")
        if tag:
            by_tag[tag] = ob
        ordered.append(ob)

    for pref in _XRAY_PRESET_PRIORITY:
        ob = by_tag.get(pref)
        if not ob:
            continue
        node = _parsed_from_xray_vless_outbound(ob, remark)
        if node:
            return node
    for ob in ordered:
        node = _parsed_from_xray_vless_outbound(ob, remark)
        if node:
            return node
    return None


def _nodes_from_vless_lines(text: str) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _VLESS_LINE_RE.findall(text):
        link = match.strip().rstrip("\",;'")
        key = link
        if key in seen:
            continue
        try:
            parsed = parse_vless_url(link)
            build_vless_outbound(parsed, tag="__probe__")
        except ValueError:
            continue
        seen.add(key)
        nodes.append(parsed)
    return nodes


def parse_subscription_body(raw: bytes | str) -> list[dict[str, Any]]:
    """
    Разбор тела подписки:
    - JSON-массив полных Xray-конфигов (по локации) → по одному узлу на локацию;
    - JSON-массив/объект со строками vless://;
    - base64 или plaintext со списком vless://.
    """
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace").strip()
    else:
        text = (raw or "").strip()
    if not text:
        raise ValueError("Пустой ответ подписки")

    # 1) JSON as-is
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        obj = None

    if isinstance(obj, list) and obj:
        if all(isinstance(x, dict) and ("outbounds" in x or "remarks" in x) for x in obj[:3]):
            nodes: list[dict[str, Any]] = []
            for cfg in obj:
                if not isinstance(cfg, dict):
                    continue
                node = _pick_xray_node_outbound(cfg)
                if node:
                    nodes.append(node)
            if nodes:
                return nodes
        if all(isinstance(x, str) for x in obj):
            joined = "\n".join(obj)
            nodes = _nodes_from_vless_lines(joined)
            if nodes:
                return nodes
    if isinstance(obj, dict):
        for key in ("servers", "nodes", "proxies", "list", "data"):
            val = obj.get(key)
            if isinstance(val, list) and val and all(isinstance(x, str) for x in val):
                nodes = _nodes_from_vless_lines("\n".join(val))
                if nodes:
                    return nodes

    # 2) base64 → text with vless://
    decoded = _try_b64_decode_text(text)
    if decoded:
        if decoded.lstrip().startswith(("[", "{")):
            try:
                return parse_subscription_body(decoded)
            except ValueError:
                pass
        nodes = _nodes_from_vless_lines(decoded)
        if nodes:
            return nodes

    # 3) plain vless lines
    nodes = _nodes_from_vless_lines(text)
    if nodes:
        return nodes

    raise ValueError("В подписке нет поддерживаемых VLESS-узлов")


def nodes_fingerprint(nodes: list[dict[str, Any]]) -> str:
    """Стабильный отпечаток набора узлов (без секретов в логах — только для сравнения)."""
    slim = []
    for n in nodes:
        params = n.get("params") if isinstance(n.get("params"), dict) else {}
        slim.append(
            {
                "server": n.get("server"),
                "port": n.get("port"),
                "uuid": n.get("uuid"),
                "params": {k: params.get(k) for k in sorted(params.keys())},
                "remark": n.get("remark") or "",
            }
        )
    return json.dumps(slim, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def serialize_nodes_cache(nodes: list[dict[str, Any]]) -> str:
    return json.dumps(nodes, ensure_ascii=False)


def load_nodes_cache(raw: str | None) -> list[dict[str, Any]]:
    if not raw or not str(raw).strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            build_vless_outbound(item, tag="__probe__")
        except ValueError:
            continue
        out.append(item)
    return out
