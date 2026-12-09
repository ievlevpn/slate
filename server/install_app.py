#!/usr/bin/env python3
"""Cross-platform clickable desktop app installer for Slate (macOS, Windows, Linux).

Creates a native clickable app icon with zero external dependencies:
  - macOS:   /Applications/Slate.app (or ~/Applications/Slate.app) — Spotlight & Finder ready
  - Windows: Start Menu + Desktop shortcut launching pythonw.exe (zero console window)
  - Linux:   ~/.local/share/applications/slate.desktop + hicolor icon
"""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import zlib

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_SCRIPT = REPO_ROOT / "server" / "slate_server.py"


def _make_png(width: int, height: int, rgba: bytes) -> bytes:
    """Encode an RGBA buffer into a valid PNG using Python stdlib only."""
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # filter type 0 (None)
        raw.extend(rgba[y * stride : (y + 1) * stride])

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), level=9))
        + chunk(b"IEND", b"")
    )


def render_slate_icon_png(size: int = 256) -> bytes:
    """Render a crisp dark-slate rounded-square blackboard icon with chalk curve & nib."""
    buf = bytearray(size * size * 4)
    pad = size * 0.08
    rad = size * 0.22
    half = size * 0.5
    inner_half = half - pad - rad

    def blend(px: int, py: int, r: int, g: int, b: int, a: float) -> None:
        if px < 0 or py < 0 or px >= size or py >= size or a <= 0.0:
            return
        a = min(1.0, a)
        idx = (py * size + px) * 4
        da = buf[idx + 3] / 255.0
        out_a = a + da * (1.0 - a)
        if out_a <= 1e-6:
            return
        buf[idx + 0] = int((r * a + buf[idx + 0] * da * (1.0 - a)) / out_a + 0.5)
        buf[idx + 1] = int((g * a + buf[idx + 1] * da * (1.0 - a)) / out_a + 0.5)
        buf[idx + 2] = int((b * a + buf[idx + 2] * da * (1.0 - a)) / out_a + 0.5)
        buf[idx + 3] = int(out_a * 255.0 + 0.5)

    # 1. Rounded-square slate blackboard with subtle vertical gradient & hairline edge
    for y in range(size):
        dy = abs(y + 0.5 - half) - inner_half
        grad = y / max(1, size - 1)
        bg_r = int(17 + grad * 10)
        bg_g = int(24 + grad * 13)
        bg_b = int(39 + grad * 18)
        for x in range(size):
            dx = abs(x + 0.5 - half) - inner_half
            sdf = math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) - rad
            cov = max(0.0, min(1.0, 0.5 - sdf))
            if cov <= 0.0:
                continue
            blend(x, y, bg_r, bg_g, bg_b, cov)
            # Subtle inner highlight border
            if -4.5 <= sdf <= -0.5:
                edge_a = cov * 0.16 * (1.0 - abs(sdf + 2.2) / 2.5)
                blend(x, y, 180, 212, 252, max(0.0, edge_a))

    # Helper: smooth anti-aliased polyline stroke
    def draw_stroke(pts: list[tuple[float, float, float]], col: tuple[int, int, int]) -> None:
        r_c, g_c, b_c = col
        for i in range(len(pts) - 1):
            x0, y0, rad0 = pts[i]
            x1, y1, rad1 = pts[i + 1]
            steps = max(4, int(math.hypot(x1 - x0, y1 - y0) * 1.5))
            for s in range(steps + 1):
                t = s / steps
                cx = x0 + (x1 - x0) * t
                cy = y0 + (y1 - y0) * t
                cr = rad0 + (rad1 - rad0) * t
                x_min = max(0, int(cx - cr - 2))
                x_max = min(size - 1, int(cx + cr + 2))
                y_min = max(0, int(cy - cr - 2))
                y_max = min(size - 1, int(cy + cr + 2))
                for py in range(y_min, y_max + 1):
                    for px in range(x_min, x_max + 1):
                        d = math.hypot(px + 0.5 - cx, py + 0.5 - cy)
                        cov = max(0.0, min(1.0, cr + 0.6 - d))
                        if cov > 0.0:
                            blend(px, py, r_c, g_c, b_c, cov)

    # 2. Subtle dotted grid inside the slate board
    step = size / 8.0
    for gy in range(2, 7):
        for gx in range(2, 7):
            cx, cy = gx * step, gy * step
            for py in range(int(cy - 2), int(cy + 3)):
                for px in range(int(cx - 2), int(cx + 3)):
                    d = math.hypot(px + 0.5 - cx, py + 0.5 - cy)
                    if d < 1.8:
                        blend(px, py, 148, 163, 184, 0.22 * (1.0 - d / 1.8))

    # 3. Flowing chalk wave ("S" flourish) in crisp warm white + sky-blue underline accent
    s_pts: list[tuple[float, float, float]] = []
    for i in range(41):
        t = i / 40.0
        ang = -0.35 * math.pi + t * 2.15 * math.pi
        if t < 0.5:
            u = t * 2.0
            cx = size * (0.64 - 0.30 * math.sin(u * math.pi) - 0.14 * u)
            cy = size * (0.27 + 0.23 * u)
        else:
            u = (t - 0.5) * 2.0
            cx = size * (0.50 + 0.24 * math.sin(u * math.pi) - 0.18 * u)
            cy = size * (0.50 + 0.23 * u)
        w = size * (0.036 + 0.012 * math.sin(t * math.pi))
        s_pts.append((cx, cy, w))
    draw_stroke(s_pts, (241, 245, 249))

    # Accent underline stroke in Slate sky-blue (#7cc4fa)
    accent_pts = [
        (size * (0.24 + 0.52 * (i / 18.0)), size * (0.80 - 0.035 * math.sin((i / 18.0) * math.pi)), size * 0.022)
        for i in range(19)
    ]
    draw_stroke(accent_pts, (124, 196, 250))

    return _make_png(size, size, bytes(buf))


def _png_to_ico(png_bytes: bytes, size: int = 256) -> bytes:
    """Wrap a PNG image in a standard Windows .ico container (Vista+ PNG-in-ICO)."""
    w = 0 if size >= 256 else size
    h = 0 if size >= 256 else size
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png_bytes), 22)
    return header + entry + png_bytes


def install_macos(target_dir: Path | None = None) -> Path:
    apps_dir = target_dir
    if apps_dir is None:
        system_apps = Path("/Applications")
        apps_dir = system_apps if os.access(system_apps, os.W_OK) else (Path.home() / "Applications")
    apps_dir.mkdir(parents=True, exist_ok=True)
    app_bundle = apps_dir / "Slate.app"
    contents = app_bundle / "Contents"
    macos_dir = contents / "MacOS"
    res_dir = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    # Generate .icns via native macOS sips + iconutil
    png_bytes = render_slate_icon_png(512)
    icns_path = res_dir / "Slate.icns"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        src_png = tmp_p / "icon_512.png"
        src_png.write_bytes(png_bytes)
        iconset = tmp_p / "Slate.iconset"
        iconset.mkdir()
        sips = shutil.which("sips")
        iconutil = shutil.which("iconutil")
        if sips and iconutil:
            for sz, name in [
                (16, "icon_16x16.png"),
                (32, "icon_16x16@2x.png"),
                (32, "icon_32x32.png"),
                (64, "icon_32x32@2x.png"),
                (128, "icon_128x128.png"),
                (256, "icon_128x128@2x.png"),
                (256, "icon_256x256.png"),
                (512, "icon_256x256@2x.png"),
                (512, "icon_512x512.png"),
            ]:
                subprocess.run(
                    [sips, "-z", str(sz), str(sz), str(src_png), "--out", str(iconset / name)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            subprocess.run(
                [iconutil, "-c", "icns", str(iconset), "-o", str(icns_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

    info_plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>Slate</string>
  <key>CFBundleDisplayName</key>
  <string>Slate</string>
  <key>CFBundleIdentifier</key>
  <string>org.slate.desktop</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>CFBundleShortVersionString</key>
  <string>0.6</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleExecutable</key>
  <string>Slate</string>
  <key>CFBundleIconFile</key>
  <string>Slate</string>
  <key>LSUIElement</key>
  <true/>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
"""
    (contents / "Info.plist").write_text(info_plist, encoding="utf-8")

    # Resolve Python binary directly (zero `uv run` wrapper process) so launch is instant
    # and macOS LaunchServices never gets wedged on a long-lived headless .app executable.
    # The launcher script starts/verifies the detached server, focuses the browser via `open`,
    # and exits 0 immediately — so every click from Spotlight/Applications/Dock works cleanly.
    py_exec = Path(sys.executable).resolve()
    launcher = macos_dir / "Slate"
    q_srv = shlex.quote(str(SERVER_SCRIPT))
    q_py = shlex.quote(str(py_exec))
    launcher_src = f"""#!/usr/bin/env bash
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
URL="http://127.0.0.1:9877/"
HEALTH="http://127.0.0.1:9877/health"
mkdir -p "$HOME/.slate"

is_up() {{
    /usr/bin/curl --noproxy '*' -sf --max-time 0.4 "$HEALTH" >/dev/null 2>&1
}}

if ! is_up; then
    PY=""
    if [ -x {q_py} ]; then
        PY={q_py}
    elif command -v python3 >/dev/null 2>&1; then
        PY="$(command -v python3)"
    fi
    if [ -z "$PY" ]; then
        /usr/bin/osascript -e 'display alert "Slate could not find Python 3" message "Please install Python 3 and re-run ./bin/slate install-app."' >/dev/null 2>&1 || true
        exit 1
    fi
    "$PY" -c 'import os, subprocess, sys
log = open(os.path.expanduser("~/.slate/launch.err.log"), "ab")
subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
' "$PY" {q_srv} --app --quiet --no-open
    # Wait up to 4 seconds (typically ready in ~150 ms)
    for _ in $(seq 1 80); do
        if is_up; then
            break
        fi
        sleep 0.05
    done
fi

/usr/bin/open "$URL"
exit 0
"""
    launcher.write_text(launcher_src, encoding="utf-8")
    os.chmod(launcher, os.stat(launcher).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # Touch bundle so Finder / LaunchServices refreshes icon immediately
    try:
        os.utime(app_bundle, None)
    except OSError:
        pass
    return app_bundle


def install_windows(desktop_shortcut: bool = True) -> Path:
    data_dir = Path.home() / ".slate"
    data_dir.mkdir(parents=True, exist_ok=True)
    ico_path = data_dir / "slate.ico"
    ico_path.write_bytes(_png_to_ico(render_slate_icon_png(256), 256))

    py_dir = Path(sys.executable).resolve().parent
    pythonw = py_dir / "pythonw.exe"
    target_exe = str(pythonw if pythonw.is_file() else Path(sys.executable).resolve())
    args = f'"{SERVER_SCRIPT}" --app --quiet'

    start_menu = Path(os.environ.get("APPDATA") or (Path.home() / "AppData/Roaming")) / (
        "Microsoft/Windows/Start Menu/Programs"
    )
    start_menu.mkdir(parents=True, exist_ok=True)
    shortcuts = [start_menu / "Slate.lnk"]
    if desktop_shortcut:
        desk = Path.home() / "Desktop"
        if desk.is_dir():
            shortcuts.append(desk / "Slate.lnk")

    def ps_q(s: str) -> str:
        return s.replace("'", "''")

    for lnk in shortcuts:
        ps = (
            "$ws = New-Object -ComObject WScript.Shell; "
            f"$s = $ws.CreateShortcut('{ps_q(str(lnk))}'); "
            f"$s.TargetPath = '{ps_q(target_exe)}'; "
            f"$s.Arguments = '{ps_q(args)}'; "
            f"$s.WorkingDirectory = '{ps_q(str(REPO_ROOT))}'; "
            f"$s.IconLocation = '{ps_q(str(ico_path))}'; "
            "$s.Description = 'Slate — Kindle Scribe Live Blackboard'; "
            "$s.Save()"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
            check=True,
        )
    return shortcuts[0]


def install_linux(target_dir: Path | None = None) -> Path:
    icon_dir = Path.home() / ".local/share/icons/hicolor/256x256/apps"
    icon_dir.mkdir(parents=True, exist_ok=True)
    icon_path = icon_dir / "slate.png"
    icon_path.write_bytes(render_slate_icon_png(256))

    apps_dir = target_dir or (Path.home() / ".local/share/applications")
    apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_path = apps_dir / "slate.desktop"

    py_exec = Path(sys.executable).resolve()
    desktop_src = f"""[Desktop Entry]
Type=Application
Name=Slate
Comment=Kindle Scribe Live Blackboard
Exec="{py_exec}" "{SERVER_SCRIPT}" --app --quiet
Path={REPO_ROOT}
Icon={icon_path}
Terminal=false
Categories=Education;Graphics;Office;
StartupNotify=false
"""
    desktop_path.write_text(desktop_src, encoding="utf-8")
    try:
        os.chmod(desktop_path, 0o755)
    except OSError:
        pass
    return desktop_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Install clickable Slate desktop app icon")
    parser.add_argument("--dir", default=None, help="Optional custom target directory (macOS/Linux)")
    args = parser.parse_args()
    target = Path(args.dir).expanduser() if args.dir else None

    if sys.platform == "darwin":
        out = install_macos(target)
        print(f"[slate] installed {out}")
        print("        Open it from Applications or Spotlight (Cmd+Space -> Slate).")
    elif sys.platform == "win32":
        out = install_windows()
        print(f"[slate] installed {out} (and Desktop shortcut)")
        print("        Launch Slate from the Start Menu or Desktop icon.")
    else:
        out = install_linux(target)
        print(f"[slate] installed {out}")
        print("        Launch Slate from your application menu.")


if __name__ == "__main__":
    main()
