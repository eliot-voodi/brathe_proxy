# Changelog

## v2.0_ws - 2026-12-13

Релиз/ветка `v2.0_ws` (не `main`). Развёртывание: `BRANCH=v2.0_ws` в README.

- Встроенный `tgws`: SOCKS5 → WebSocket Telegram (`/apiws`), MTProto без внешнего VLESS.
- Клиентский MTProto по-прежнему на порту **2053**.
- Панель HTTPS на домене, WEB-прокси на `/telegram/web`.
- tgws: пул готовых WSS (быстрее медиа), telemt не отключает SOCKS из‑за health-check DC.

## 1.1.3 - 2026-12-13

- Built-in `tgws` SOCKS5→WebSocket egress for MTProto (Telegram Web `/apiws`), so DC `:443` blocks do not require an external VLESS.
- Own small Go process (stdlib only), capped at ~4k connections / 192MB — not Flowseal/tg-ws-proxy.

## 1.1.2 - 2026-12-13

- Installer works unattended over SSH (`NONINTERACTIVE=1` / no TTY): `read` no longer aborts `set -e`.
- Re-install preserves `.env` secrets and extra keys; does not fail because Docker already owns ports.
- Caddy serves the admin panel on `https://DOMAIN/` and Telegram WEB proxy on `/telegram/web`.
- Opens and checks host ports 80/443; writes `WEB_PROXY_PUBLIC_HOST` into `.env`.
- apt: if `security.debian.org` 404s, install git/curl from the distro suite instead of aborting.
- Force LF line endings (`.gitattributes`) so `install.sh` / `entrypoint.sh` do not fail with `set: pipefail: invalid option name` after a Windows checkout.

## 1.1.1 - 2026-12-08

- VLESS: режим подписки по URL (base64 `vless://` или JSON Xray-конфигов по узлам).
- Автообновление подписки каждый час; при недоступности URL сохраняется последний рабочий набор.
- Несколько узлов → sing-box `urltest` (leastPing); конфиг валидируется (`sing-box check`) перед применением.

## 1.1.0 - 2026-11-08

- New protocol: Telegram WEB proxy (`tg://webproxy`) via telemt `transport = "web"` behind Caddy on `:443`.
- Per-user `allow_web` flag (UI checkbox, row menu toggle, "copy TG WEB" link, CSV import/report column); reuses the user's MTProto secret in `dd` mode.
- Migration enables WEB for every existing user that has MTProto.

## 1.0.1 - 2026-04-23

- Preserve MTProto secrets on restore, so existing `tg://proxy` links remain valid after backup recovery.
- Fix 3proxy credentials rendering for passwords with special characters (including `$`), preventing proxy startup failures.
- Improve installer safety:
  - installer runs in HTTP mode for panel UI and does not manage TLS termination;
  - explicit host port availability checks before starting Docker stack with clear error messages.
