#!/bin/sh
# Launcher for Slate on jailbroken Kindle Scribe (B&W and Scribe Colorsoft).
#
# Examples:
#   sh /mnt/us/slate/launch-slate.sh 192.168.1.42:9876               # Native Slate App (default)
#   sh /mnt/us/slate/launch-slate.sh 192.168.1.42:9876 --shadow      # Shadow Mode (Kindle Notebook)
#   sh /mnt/us/slate/launch-slate.sh 192.168.15.201:9876             # USB networking (<1 ms)
#   sh /mnt/us/slate/launch-slate.sh my-laptop.tailnet.ts.net:9876   # Tailscale SOCKS5h

set -eu

DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SRC_BIN="$DIR/slate-kindle"
# /mnt/us is mounted noexec on Kindle (fuse.fsp); stage binary in /tmp to execute,
# and always remove the staged copy on exit so zero bytes remain in /tmp RAM.
BIN="/tmp/slate-kindle"
cp "$SRC_BIN" "$BIN"
chmod 755 "$BIN"
CHILD_PID=""
cleanup() {
    if [ -n "$CHILD_PID" ]; then
        kill -TERM "$CHILD_PID" 2>/dev/null || true
        wait "$CHILD_PID" 2>/dev/null || true
    fi
    rm -f "$BIN"
}
trap cleanup EXIT INT TERM HUP

# Needed for native X11 app when launched over SSH
export DISPLAY="${DISPLAY:-:0.0}"

if [ $# -lt 1 ]; then
    echo "Usage: $0 <host[:port]> [extra slate-kindle flags...]" >&2
    exit 1
fi

TARGET="$1"
shift

# Clean up any stale wet-ink session marker left by an unclean crash
"$BIN" --reset-wet-ink 2>/dev/null || true

# Auto-enable Tailscale userspace SOCKS5h proxy on rootless Kindle Scribe
# when targeting a Tailscale MagicDNS (*.ts.net) or CGNAT (100.*) host.
if [ -z "${ALL_PROXY:-}" ]; then
    case "$TARGET" in
        *.ts.net|*.ts.net:*|100.*)
            export ALL_PROXY="socks5h://127.0.0.1:1055"
            echo "[slate] using Tailscale proxy $ALL_PROXY" >&2
            ;;
    esac
fi

# On Scribe Colorsoft lockdown, outbound networking requires group 4242 via chpst.
if command -v chpst >/dev/null 2>&1; then
    chpst -u 0:4242 "$BIN" "$TARGET" "$@" &
else
    "$BIN" "$TARGET" "$@" &
fi
CHILD_PID=$!
wait "$CHILD_PID"
RC=$?
CHILD_PID=""
exit "$RC"
