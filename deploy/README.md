# AryChess — 1-VPS Production Deployment Guide

This guide covers deploying AryChess as a public web application using the slim non-root Docker image behind Caddy (automatic HTTPS + static file offloading) or Nginx.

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

The database lives in the `./state` bind mount, so it sits outside the image and is git-ignored: `git pull`, image rebuilds and container restarts never touch it. To keep it outside the checkout too (survives a re-clone or `git clean -x`), set `ARYCHESS_DATA_DIR` in `.env` and move existing data once, with the app stopped:

```bash
sudo mkdir -p /var/lib/arychess && sudo chown 1000:1000 /var/lib/arychess
echo 'ARYCHESS_DATA_DIR=/var/lib/arychess' >> .env
sudo docker compose -f docker-compose.vps.yml stop arychess
sudo mv state/* /var/lib/arychess/
sudo docker compose -f docker-compose.vps.yml up -d
```

Launch the production stack (`arychess` on an internal Docker network + `caddy` handling TLS, HTTP/3, compression, and `/assets/*` static offloading):

```bash
SITE_DOMAIN=chess.example.com docker compose -f docker-compose.prod.yml up -d --build
```

Verify health and logs:

```bash
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs -f caddy arychess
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
| `ARYCHESS_PUBLIC` | `1` | Enables public-web hardening (disables server Stockfish, enforces `X-Chess-Client`, enables rate limiter). |
| `ARYCHESS_HOST` | `0.0.0.0` | Uvicorn bind address. |
| `PORT` | `8000` | Uvicorn listen port (honored automatically on PaaS platforms). |
| `ARYCHESS_DB_PATH` | `/app/state/arychess.db` | SQLite archive database path (WAL mode). |
| `ARYCHESS_MAX_SESSIONS` | `2000` | Maximum concurrent active in-memory game sessions before LRU eviction. |
| `ARYCHESS_MAX_ROOMS` | `1000` | Maximum concurrent online rooms. |
| `ARYCHESS_IDLE_TTL` | `1800` | Idle session/room expiry in seconds (30 minutes). |
| `ARYCHESS_MAX_GAMES_PER_CLIENT` | `100` | Maximum archived games retained per `X-Chess-Client` ID. |
| `ARYCHESS_RATE_LIMIT` | enabled (`!= "0"`) | Set to `0` to disable the built-in per-IP Python rate limiter. |
| `ARYCHESS_FORWARDED_ALLOW_IPS` | `""` (`Dockerfile`) / `172.16.0.0/12,10.0.0.0/8,127.0.0.1` (`prod`) | Trusted proxy IPs for `--proxy-headers` (`X-Forwarded-For`). Empty in the base image means proxy headers are disabled unless a deploy sets it. |
| `ARYCHESS_MAX_TOTAL_GAMES` | `10000` | Global cap on archived games in public mode; oldest games are pruned first. |
| `ARYCHESS_MAX_TOTAL_TRACKED_PLAYERS` | `2000` | Global cap on tracked players in public mode; oldest players are pruned first. |

> **Retention:** In public web mode, archived games are automatically deleted
> 60 days after their last update (and tracked players idle that long are
> pruned too). Global capacity caps (`ARYCHESS_MAX_TOTAL_GAMES`,
> `ARYCHESS_MAX_TOTAL_TRACKED_PLAYERS`) may remove the oldest rows sooner.

## 4. Why `--workers 1` Is Required

`SessionManager`, `RoomManager`, and the WebSocket `RoomHub` hold live boards, clocks, and room socket subscriptions in memory inside a single asyncio event loop. Running multiple worker processes (`--workers > 1`) would split room state and WebSocket broadcasts across separate processes and break online rooms. A single Uvicorn worker comfortably handles 1,000+ concurrent users because Stockfish runs in the browser via WASM and homepage boots allocate zero sessions.

## 5. SQLite Hot Backups

SQLite runs in WAL mode. Never copy the raw `.db` file while the server is writing without using SQLite's online backup API.

On the VPS host (if `sqlite3` is installed):

```bash
sqlite3 ./state/arychess.db ".backup './state/arychess.backup.db'"
```

Or inside the running container using Python's built-in `sqlite3` module (no extra packages needed):

```bash
docker compose -f docker-compose.prod.yml exec arychess \
  python -c "import sqlite3; src=sqlite3.connect('/app/state/arychess.db'); dst=sqlite3.connect('/app/state/arychess.backup.db'); src.backup(dst); dst.close(); src.close()"
```

## 6. Existing Host Caddy (Multi-Site VPS)

If the server already runs Caddy as a systemd service and hosts other sites, do **not** use `docker-compose.prod.yml` (it starts a second Caddy that fights for ports 80/443). Use the app-only `docker-compose.vps.yml` at the repo root, which publishes the app on loopback only and lets the host Caddy proxy to it:

```bash
git clone --depth 1 https://github.com/alrzfrscn/AryChess.git /home/ubuntu/apps/arychess
cd /home/ubuntu/apps/arychess
mkdir -p state && sudo chown -R 1000:1000 state
sudo docker compose -f docker-compose.vps.yml up -d --build
curl -fsS http://127.0.0.1:8000/api/health
```

Then append the site blocks to `/etc/caddy/Caddyfile` (back it up first) and reload:

```caddyfile
www.arychess.ir {
	tls {
		acme disable_tlsalpn_challenge
	}
	redir https://arychess.ir{uri} permanent
}

arychess.ir {
	tls {
		acme disable_tlsalpn_challenge
	}
	encode zstd gzip
	log {
		output stdout
		format json
	}
	reverse_proxy 127.0.0.1:8000 {
		header_up X-Real-IP {remote_host}
	}
}
```

```bash
sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak.$(date +%F-%H%M%S)
sudo caddy fmt --overwrite /etc/caddy/Caddyfile   # optional
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Keep DNS records **DNS only** in Cloudflare (grey cloud) and SSL/TLS mode `Full (strict)`; Caddy issues and renews the origin Let's Encrypt certificate itself.

## 7. Nginx Alternative

If you already terminate TLS with Nginx on the host instead of Caddy:

1. Run the app container bound to loopback (`127.0.0.1:8000:8000`) or use `docker-compose.yml`.
2. Copy `src/arychess/web` to `/srv/web` (or point `root` in `deploy/nginx.conf` to your checkout's `src/arychess/web` directory).
3. Install `deploy/nginx.conf` into `/etc/nginx/conf.d/arychess.conf`, update `server_name` and TLS paths, then run `sudo nginx -t && sudo systemctl reload nginx`.

## 8. Optional Cloudflare Setup

If placing Cloudflare in front of your VPS:

- **SSL/TLS encryption mode:** `Full (strict)` (Caddy handles origin Let's Encrypt certs automatically).
- **Network -> WebSockets:** `Enabled` (required for `/ws/room/*` live room push updates).
- **Origin IP forwarding:** `ARYCHESS_FORWARDED_ALLOW_IPS` trusts Caddy's Docker bridge subnet so Caddy passes the real client IP via `X-Forwarded-For` (when proxied through Cloudflare, Caddy receives Cloudflare's edge IP unless configured with Cloudflare trusted proxies).
