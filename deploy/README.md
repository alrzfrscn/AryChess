# Chess Master — 1-VPS Production Deployment Guide

This guide covers deploying Chess Master as a public web application using the slim non-root Docker image behind Caddy (automatic HTTPS + static file offloading) or Nginx.

## 1. Prerequisites

- A Linux VPS (1–2 vCPU, 1 GB RAM is plenty; Stockfish runs client-side in WebAssembly).
- Docker and Docker Compose v2 (`docker compose`).
- A domain name (e.g., `chess.example.com`) with `A` / `AAAA` DNS records pointing to your VPS IP, with ports `80` and `443` open in your firewall.

## 2. Quick Start (Docker + Caddy)

Prepare the persistent SQLite state directory (owned by UID `1000`, matching the non-root `chess` user in the container):

```bash
mkdir -p state
sudo chown -R 1000:1000 state
```

Launch the production stack (`chess-master` on an internal Docker network + `caddy` handling TLS, HTTP/3, compression, and `/assets/*` static offloading):

```bash
SITE_DOMAIN=chess.example.com docker compose -f docker-compose.prod.yml up -d --build
```

Verify health and logs:

```bash
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs -f caddy chess-master
```

For quick local/single-container testing on port `8000` without Caddy:

```bash
docker compose up -d --build
curl -fsS http://127.0.0.1:8000/api/health
```

## 3. Environment Variables

| Variable | Default (Docker) | Purpose |
| --- | --- | --- |
| `SITE_DOMAIN` | `localhost` | Public hostname for Caddy automatic TLS (in `docker-compose.prod.yml`). |
| `CHESS_MASTER_PUBLIC` | `1` | Enables public-web hardening (disables server Stockfish, enforces `X-Chess-Client`, enables rate limiter). |
| `CHESS_MASTER_HOST` | `0.0.0.0` | Uvicorn bind address. |
| `PORT` | `8000` | Uvicorn listen port (honored automatically on PaaS platforms). |
| `CHESS_MASTER_DB_PATH` | `/app/state/chess_master.db` | SQLite archive database path (WAL mode). |
| `CHESS_MASTER_MAX_SESSIONS` | `2000` | Maximum concurrent active in-memory game sessions before LRU eviction. |
| `CHESS_MASTER_MAX_ROOMS` | `1000` | Maximum concurrent online rooms. |
| `CHESS_MASTER_IDLE_TTL` | `1800` | Idle session/room expiry in seconds (30 minutes). |
| `CHESS_MASTER_MAX_GAMES_PER_CLIENT` | `100` | Maximum archived games retained per `X-Chess-Client` ID. |
| `CHESS_MASTER_RATE_LIMIT` | enabled (`!= "0"`) | Set to `0` to disable the built-in per-IP Python rate limiter. |
| `CHESS_MASTER_FORWARDED_ALLOW_IPS` | `*` (`Dockerfile`) / `172.16.0.0/12,10.0.0.0/8,127.0.0.1` (`prod`) | Trusted proxy IPs for `--proxy-headers` (`X-Forwarded-For`). |

## 4. Why `--workers 1` Is Required

`SessionManager`, `RoomManager`, and the WebSocket `RoomHub` hold live boards, clocks, and room socket subscriptions in memory inside a single asyncio event loop. Running multiple worker processes (`--workers > 1`) would split room state and WebSocket broadcasts across separate processes and break online rooms. A single Uvicorn worker comfortably handles 1,000+ concurrent users because Stockfish runs in the browser via WASM and homepage boots allocate zero sessions.

## 5. SQLite Hot Backups

SQLite runs in WAL mode. Never copy the raw `.db` file while the server is writing without using SQLite's online backup API.

On the VPS host (if `sqlite3` is installed):

```bash
sqlite3 ./state/chess_master.db ".backup './state/chess_master.backup.db'"
```

Or inside the running container using Python's built-in `sqlite3` module (no extra packages needed):

```bash
docker compose -f docker-compose.prod.yml exec chess-master \
  python -c "import sqlite3; src=sqlite3.connect('/app/state/chess_master.db'); dst=sqlite3.connect('/app/state/chess_master.backup.db'); src.backup(dst); dst.close(); src.close()"
```

## 6. Nginx Alternative

If you already terminate TLS with Nginx on the host instead of Caddy:

1. Run the app container bound to loopback (`127.0.0.1:8000:8000`) or use `docker-compose.yml`.
2. Copy `src/chess_master/web` to `/srv/web` (or point `root` in `deploy/nginx.conf` to your checkout's `src/chess_master/web` directory).
3. Install `deploy/nginx.conf` into `/etc/nginx/conf.d/chess-master.conf`, update `server_name` and TLS paths, then run `sudo nginx -t && sudo systemctl reload nginx`.

## 7. Optional Cloudflare Setup

If placing Cloudflare in front of your VPS:

- **SSL/TLS encryption mode:** `Full (strict)` (Caddy handles origin Let's Encrypt certs automatically).
- **Network -> WebSockets:** `Enabled` (required for `/ws/room/*` live room push updates).
- **Origin IP forwarding:** `CHESS_MASTER_FORWARDED_ALLOW_IPS` trusts Caddy's Docker bridge subnet so Caddy passes the real client IP via `X-Forwarded-For` (when proxied through Cloudflare, Caddy receives Cloudflare's edge IP unless configured with Cloudflare trusted proxies).
