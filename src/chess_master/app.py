"""Application entry point: serve the UI, then hand it to PyWebView."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

from chess_master.bridge.api import ChessMasterApi, is_public_web_env
from chess_master.bridge.web_server import WebAppServer
from chess_master.paths import WEB_ROOT

__all__ = ["main", "run_app", "run_server"]

logger = logging.getLogger(__name__)

WINDOW_TITLE = "Chess Master — Precision Play"
WINDOW_WIDTH = 1440
WINDOW_HEIGHT = 900
MIN_WIDTH = 1280
MIN_HEIGHT = 820
BACKGROUND = "#0B0E12"


def _storage_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    path = base / "ChessMaster" / "WebView"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ChessMaster.Desktop.1")
    except Exception:  # pragma: no cover - cosmetic only
        logger.debug("Could not set the Windows app id", exc_info=True)


def _env_int_or(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def run_server(
    port: int = 8765,
    *,
    host: str = "127.0.0.1",
    engine_path: str | None = None,
    public_web: bool = False,
    use_asgi: bool = True,
) -> int:
    """Run the web UI + HTTP/WebSocket API headlessly."""

    effective_public = bool(public_web or is_public_web_env())
    if effective_public or use_asgi:
        try:
            import uvicorn

            from chess_master.bridge.asgi_app import create_asgi_app
        except ImportError:
            if effective_public or host != "127.0.0.1":
                logger.error(
                    "Starlette and Uvicorn are required for public/non-loopback web mode. "
                    "Install with `pip install -e \".[web]\"`."
                )
                return 1
            logger.debug("ASGI extras not installed; falling back to legacy WebAppServer.")
        else:
            db_path = os.environ.get("CHESS_MASTER_DB_PATH") or None
            max_sessions = _env_int_or("CHESS_MASTER_MAX_SESSIONS", 2000)
            max_rooms = _env_int_or("CHESS_MASTER_MAX_ROOMS", 1000)
            asgi_app = create_asgi_app(
                public_web=effective_public,
                engine_path=None if effective_public else engine_path,
                db_path=db_path,
                max_sessions=max_sessions,
                max_rooms=max_rooms,
                max_games_per_client=100 if effective_public else None,
            )
            uvicorn.run(asgi_app, host=host, port=port, workers=1)
            return 0

    api = ChessMasterApi(engine_path=engine_path)
    server = WebAppServer(WEB_ROOT, api, host=host, port=port, expose_api=True)
    stop_event = threading.Event()
    previous_handlers: dict[int, object] = {}

    def _request_stop(_signum: int, _frame: object) -> None:
        stop_event.set()

    if threading.current_thread() is threading.main_thread():
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    previous_handlers[sig] = signal.getsignal(sig)
                    signal.signal(sig, _request_stop)
                except (OSError, ValueError):
                    pass

    try:
        server.start()
        print(f"Chess Master dev server: {server.url}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)
        while not stop_event.wait(0.5):
            pass
        print("\nStopping Chess Master dev server.", flush=True)
        return 0
    except KeyboardInterrupt:
        print("\nStopping Chess Master dev server.", flush=True)
        return 0
    finally:
        for sig, handler in previous_handlers.items():
            try:
                signal.signal(sig, handler)  # type: ignore[arg-type]
            except (OSError, ValueError):
                pass
        server.stop()
        api._shutdown()


def run_app(
    *,
    debug: bool = False,
    http_api: bool = False,
    smoke_test: bool = False,
    engine_path: str | None = None,
) -> int:
    """Launch the desktop window. Imports PyWebView lazily for headless use."""

    _set_windows_app_id()

    try:
        import webview
    except ImportError:
        logger.error(
            "PyWebView is not installed. Run `pip install -e .` inside the project virtualenv."
        )
        return 1

    api = ChessMasterApi(engine_path=engine_path)
    server = WebAppServer(WEB_ROOT, api, expose_api=http_api)
    try:
        server.start()
        window = webview.create_window(
            WINDOW_TITLE,
            f"{server.url}?desktop=1",
            js_api=api,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            min_size=(MIN_WIDTH, MIN_HEIGHT),
            background_color=BACKGROUND,
            text_select=True,
            easy_drag=False,
            zoomable=False,
            confirm_close=False,
            hidden=smoke_test,
        )

        if smoke_test:
            logger.info("Smoke-test window created (hidden); closing in 3 seconds.")

            def _close_after_delay() -> None:
                time.sleep(3.0)
                try:
                    window.destroy()
                except Exception:  # pragma: no cover - best-effort shutdown
                    logger.debug("Smoke-test destroy failed", exc_info=True)

            threading.Thread(target=_close_after_delay, daemon=True).start()

        webview.start(
            debug=debug,
            http_server=False,
            private_mode=False,
            storage_path=str(_storage_path()),
        )
        return 0
    finally:
        server.stop()
        api._shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="chess-master",
        description="Chess Master — a precision chess desktop studio.",
    )
    parser.add_argument("--debug", action="store_true", help="Enable PyWebView developer tools.")
    parser.add_argument(
        "--http-api",
        action="store_true",
        help="Expose the JSON API over loopback for browser-based UI testing (development only).",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Run the web UI and API without opening a desktop window.",
    )
    parser.add_argument(
        "--public-web",
        action="store_true",
        help="Run --serve with public-web hardening enabled (also reads CHESS_MASTER_PUBLIC).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Port for --serve (default 8765 or $PORT) or the desktop asset server (default: random).",
    )
    parser.add_argument(
        "--host",
        default=None,
        metavar="ADDRESS",
        help="Bind address for --serve (default 127.0.0.1 or $CHESS_MASTER_HOST; use 0.0.0.0 for LAN).",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Open a hidden window, then close it after three seconds. Used by CI.",
    )
    parser.add_argument(
        "--engine",
        default=None,
        metavar="PATH",
        help="Path to the Stockfish executable (overrides STOCKFISH_PATH and auto-detection).",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.serve:
        host = args.host or os.environ.get("CHESS_MASTER_HOST") or "127.0.0.1"
        port = args.port
        if port is None:
            try:
                port = int(os.environ.get("CHESS_MASTER_PORT") or os.environ.get("PORT") or 8765)
            except ValueError:
                port = 8765
        if args.public_web or is_public_web_env():
            return run_server(port, host=host, engine_path=args.engine, public_web=True)
        return run_server(port, host=host, engine_path=args.engine)
    return run_app(
        debug=args.debug,
        http_api=args.http_api,
        smoke_test=args.smoke_test,
        engine_path=args.engine,
    )


if __name__ == "__main__":
    raise SystemExit(main())
