#!/usr/bin/env python3
"""Slate laptop bridge server CLI entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import socket
from pathlib import Path

from slate import (
    BoardState,
    FLAG_BUTTON,
    FLAG_CHARGING,
    FLAG_ERASER,
    FLAG_HELLO_COLOR,
    FLAG_HELLO_SHADOW,
    MAGIC,
    MSG_CTRL_CLEAR,
    MSG_CTRL_PAGE_NEW,
    MSG_CTRL_PAGE_NEXT,
    MSG_CTRL_PAGE_PREV,
    MSG_CTRL_PING,
    MSG_CTRL_REDO,
    MSG_CTRL_UNDO,
    MSG_DEVICE_STATUS,
    MSG_EDIT_STROKES,
    MSG_MOVE_STROKES,
    MSG_PAGE_DELETE,
    MSG_PAGE_GOTO,
    MSG_PEN_DOWN,
    MSG_PEN_LEAVE,
    MSG_PEN_MOVE,
    MSG_PEN_NEAR,
    MSG_PEN_UP,
    MSG_REQ_OVERVIEW,
    MSG_SET_CANVAS,
    MSG_SET_TEMPLATE,
    MSG_SET_TOOL,
    MSG_SNAP_STROKE,
    MSG_SYNC_BACKDROP,
    MSG_SYNC_OVERVIEW,
    MSG_SYNC_PAGE,
    PROTO_VERSION,
    SessionStore,
    SlateServer,
)

__all__ = [
    "BoardState",
    "SessionStore",
    "SlateServer",
    "MAGIC",
    "PROTO_VERSION",
    "MSG_PEN_NEAR",
    "MSG_PEN_DOWN",
    "MSG_PEN_MOVE",
    "MSG_PEN_UP",
    "MSG_PEN_LEAVE",
    "MSG_CTRL_UNDO",
    "MSG_CTRL_REDO",
    "MSG_CTRL_CLEAR",
    "MSG_CTRL_PAGE_NEXT",
    "MSG_CTRL_PAGE_PREV",
    "MSG_CTRL_PAGE_NEW",
    "MSG_CTRL_PING",
    "MSG_SET_TOOL",
    "MSG_SET_CANVAS",
    "MSG_SET_TEMPLATE",
    "MSG_SNAP_STROKE",
    "MSG_MOVE_STROKES",
    "MSG_EDIT_STROKES",
    "MSG_PAGE_GOTO",
    "MSG_PAGE_DELETE",
    "MSG_REQ_OVERVIEW",
    "MSG_SYNC_PAGE",
    "MSG_SYNC_BACKDROP",
    "MSG_SYNC_OVERVIEW",
    "MSG_DEVICE_STATUS",
    "FLAG_ERASER",
    "FLAG_BUTTON",
    "FLAG_CHARGING",
    "FLAG_HELLO_SHADOW",
    "FLAG_HELLO_COLOR",
]


def _local_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


async def _amain(args: argparse.Namespace) -> None:
    server = SlateServer(
        tcp_host=args.tcp_host,
        tcp_port=args.tcp_port,
        http_host=args.http_host,
        http_port=args.http_port,
        data_dir=Path(args.data_dir) if args.data_dir else None,
        persist=not args.no_persist,
    )
    await server.start()
    lan_ip = _local_lan_ip()
    print(f"  Kindle (LAN):  sh /mnt/us/slate/launch-slate.sh {lan_ip}:{server.tcp_port}")
    print(f"  Kindle (USB):  sh /mnt/us/slate/launch-slate.sh 192.168.15.201:{server.tcp_port}")
    print(f"  Simulator:     ./kindle/slate-sim --demo --port {server.tcp_port}")
    print("  Press Ctrl+C to stop.", flush=True)
    try:
        await asyncio.Future()
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        await server.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Slate Kindle Scribe live blackboard server")
    parser.add_argument("--tcp-host", default="0.0.0.0", help="Bind address for Kindle TCP stream")
    parser.add_argument("--tcp-port", type=int, default=9876, help="Port for Kindle TCP stream")
    parser.add_argument("--http-host", default="127.0.0.1", help="Bind address for browser UI")
    parser.add_argument("--http-port", type=int, default=9877, help="Port for browser UI & WebSocket")
    parser.add_argument("--data-dir", default=None, help="Session/asset storage dir (default: ~/.slate)")
    parser.add_argument("--no-persist", action="store_true", help="Run in memory without saving sessions")
    args = parser.parse_args()
    try:
        asyncio.run(_amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
