"""Build the standalone Windows desktop app.

Usage::

    .\\.venv\\Scripts\\python.exe scripts\\build_exe.py

Produces ``dist/ChessMaster/ChessMaster.exe`` (onedir, self-contained with
Stockfish and a writable ``state/``) plus a portable zip next to it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
APP_NAME = "ChessMaster"
VERSION = "1.0.0"
DIST_ROOT = ROOT / "dist"
APP_DIR = DIST_ROOT / APP_NAME
ICON_PATH = ROOT / "assets" / "icon.ico"
ENTRY_PATH = ROOT / "build" / "pyinstaller_entry.py"
ZIP_PATH = DIST_ROOT / f"{APP_NAME}-v{VERSION}-win64-portable.zip"

WEB_DIR = ROOT / "src" / "chess_master" / "web"
LOGO_SVG = WEB_DIR / "assets" / "logo.svg"
ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
VENDOR_STOCKFISH = WEB_DIR / "assets" / "vendor" / "stockfish"
OPENINGS_TSV = ROOT / "src" / "chess_master" / "analysis" / "openings_data.tsv"
LOCAL_STOCKFISH = ROOT / "bin" / "stockfish"


def _run(command: list[str]) -> None:
    print(">", subprocess.list2cmdline(command), flush=True)
    subprocess.run(command, cwd=ROOT, check=True)


def _find_browser() -> str | None:
    for name in ("msedge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES")):
        if not base:
            continue
        for relative in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
            candidate = Path(base) / relative
            if candidate.is_file():
                return str(candidate)
    return None


def _render_logo(size: int = 1024) -> Image.Image | None:
    """Screenshot logo.svg through headless Edge/Chrome so gradients match exactly."""
    browser = _find_browser()
    if browser is None:
        return None
    with tempfile.TemporaryDirectory(prefix="chessmaster-icon-") as tmp:
        html = Path(tmp) / "logo.html"
        png = Path(tmp) / "logo.png"
        html.write_text(
            "<!doctype html><meta charset=utf-8><style>"
            "html,body{margin:0;padding:0;background:transparent;overflow:hidden}"
            f"svg{{display:block;width:{size}px;height:{size}px}}"
            f"</style>{LOGO_SVG.read_text(encoding='utf-8')}",
            encoding="utf-8",
        )
        subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--force-device-scale-factor=1",
                "--no-first-run",
                "--no-default-browser-check",
                "--default-background-color=00000000",
                f"--user-data-dir={Path(tmp) / 'profile'}",
                f"--window-size={size},{size}",
                f"--screenshot={png}",
                html.as_uri(),
            ],
            check=False,
            capture_output=True,
            timeout=90,
        )
        if not png.is_file():
            return None
        with Image.open(png) as shot:
            return shot.convert("RGBA").copy()


def generate_icon(path: Path = ICON_PATH) -> Path:
    """Sync the Windows icon from logo.svg, never replacing a newer icon with a stale drawing."""
    if path.is_file() and path.stat().st_mtime >= LOGO_SVG.stat().st_mtime:
        print(f"Icon is up to date: {path}")
        return path
    image = _render_logo()
    if image is None:
        if path.is_file():
            print(f"warning: no headless browser found; keeping existing {path}")
            return path
        raise SystemExit(
            "Cannot render logo.svg: no headless Edge/Chrome found and assets/icon.ico is missing."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="ICO", sizes=ICON_SIZES)
    print(f"Wrote {path} from {LOGO_SVG.name}")
    return path


def _write_entry() -> Path:
    ENTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    ENTRY_PATH.write_text(
        "from chess_master.app import main\n\nraise SystemExit(main())\n",
        encoding="utf-8",
    )
    return ENTRY_PATH


def _copy_stockfish() -> Path:
    target = APP_DIR / "bin" / "stockfish"
    target.mkdir(parents=True, exist_ok=True)
    if not LOCAL_STOCKFISH.is_dir():
        raise SystemExit(
            "bin/stockfish/ is missing. Put a Stockfish binary there before building."
        )
    binaries = [
        path
        for path in LOCAL_STOCKFISH.iterdir()
        if path.is_file() and path.name.lower().startswith("stockfish")
    ]
    if not binaries:
        raise SystemExit("No stockfish* binary found in bin/stockfish/.")
    for path in binaries:
        shutil.copy2(path, target / path.name)
    copying = LOCAL_STOCKFISH / "Copying.txt"
    if copying.is_file():
        shutil.copy2(copying, target / copying.name)
    return target


def _zip_app() -> Path:
    ZIP_PATH.unlink(missing_ok=True)
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(APP_DIR.rglob("*")):
            if path.is_file():
                archive.write(path, Path(APP_NAME) / path.relative_to(APP_DIR))
    return ZIP_PATH


def _check_wasm_engine() -> None:
    missing = [
        name
        for name in ("stockfish-lite.js", "stockfish-lite.wasm")
        if not (VENDOR_STOCKFISH / name).is_file()
    ]
    if missing:
        raise SystemExit(
            f"Vendored browser engine is incomplete ({', '.join(missing)}). Run `npm run vendor`."
        )


def build() -> Path:
    _run(["npm.cmd" if os.name == "nt" else "npm", "run", "build"])
    _check_wasm_engine()
    icon = generate_icon()
    entry = _write_entry()

    _run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onedir",
            "--windowed",
            "--name",
            APP_NAME,
            "--icon",
            str(icon),
            "--distpath",
            str(DIST_ROOT),
            "--workpath",
            str(ROOT / "build" / "pyinstaller"),
            "--specpath",
            str(ROOT / "build"),
            "--paths",
            str(ROOT / "src"),
            "--add-data",
            f"{WEB_DIR}{os.pathsep}chess_master/web",
            "--add-data",
            f"{OPENINGS_TSV}{os.pathsep}chess_master/analysis",
            "--collect-submodules",
            "webview",
            "--hidden-import",
            "webview.platforms.winforms",
            str(entry),
        ]
    )

    _copy_stockfish()
    (APP_DIR / "state").mkdir(parents=True, exist_ok=True)
    return APP_DIR


def main() -> int:
    app_dir = build()
    archive = _zip_app()
    exe = app_dir / f"{APP_NAME}.exe"
    print(f"\nDesktop app: {exe}")
    print(f"Portable zip: {archive}")
    print(f"Smoke test:   {exe} --smoke-test")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
