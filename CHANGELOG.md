# Changelog

## 3.0 - 2026-12-24

- Рабочая версия панели с сервера: HTTP, MTProto, Telegram WEB и цепочка VLESS через sing-box.
- VLESS: режим подписки по URL (base64 `vless://` или JSON Xray-конфигов по узлам).
- Если задан `CLOUDFLARE_API_TOKEN`, при старте контейнера backend A-запись домена обновляется на текущий публичный IP с TTL 60 секунд (DNS only).
- Backup панели — ZIP с `panel.db` и `.env`; restore из такого архива возвращает и базу, и окружение.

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
