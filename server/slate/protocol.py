"""SLTE v1.1 wire protocol constants and binary unpackers."""

from __future__ import annotations

import struct

MAGIC = b"SLTE"
PROTO_VERSION = 1

# Pen events (16 bytes: 1 type + 15 payload)
MSG_PEN_NEAR = 0x01
MSG_PEN_DOWN = 0x02
MSG_PEN_MOVE = 0x03
MSG_PEN_UP = 0x04
MSG_PEN_LEAVE = 0x05

# Control frames (1 byte)
MSG_CTRL_UNDO = 0x10
MSG_CTRL_REDO = 0x11
MSG_CTRL_CLEAR = 0x12
MSG_CTRL_PAGE_NEXT = 0x13
MSG_CTRL_PAGE_PREV = 0x14
MSG_CTRL_PAGE_NEW = 0x15
MSG_CTRL_PING = 0x1F

# Extended frames
MSG_SET_TOOL = 0x20       # +3 bytes: <BBB (tool_id, color_idx, width_10x)
MSG_SET_CANVAS = 0x21     # +4 bytes: <HH  (width, height)
MSG_DEVICE_STATUS = 0x22  # +3 bytes: <BbB (battery_pct 0..100 or 255, rssi_dbm, flags)
MSG_SET_TEMPLATE = 0x23   # +1 byte:  <B   (0=blank, 1=ruled, 2=dots, 3=graph)

FLAG_ERASER = 0x01
FLAG_BUTTON = 0x02
FLAG_CHARGING = 0x01

TOOL_NAMES = {0: "pen", 1: "highlighter", 2: "eraser", 3: "marker", 4: "pencil"}
TOOL_IDS = {v: k for k, v in TOOL_NAMES.items()}
TEMPLATE_NAMES = {0: "blank", 1: "ruled", 2: "dots", 3: "graph"}
TEMPLATE_IDS = {v: k for k, v in TEMPLATE_NAMES.items()}


def unpack_hello_header(data: bytes) -> tuple[bytes, int, int, int, int, int, int]:
    return struct.unpack("<4sBBHHHH", data)


def unpack_pen_payload(data: bytes) -> tuple[float, float, float, int, int]:
    ux, uy, up, flags, t_ms = struct.unpack("<HHHBQ", data)
    return ux / 65535.0, uy / 65535.0, up / 65535.0, flags, t_ms


def unpack_tool_payload(data: bytes) -> tuple[str, int, float]:
    tool_id, color_idx, width_10x = struct.unpack("<BBB", data)
    return TOOL_NAMES.get(tool_id, "pen"), color_idx, width_10x / 10.0


def unpack_canvas_payload(data: bytes) -> tuple[int, int]:
    w, h = struct.unpack("<HH", data)
    return max(1, w), max(1, h)


def unpack_status_payload(data: bytes) -> tuple[int | None, int | None, bool]:
    batt, rssi, flags = struct.unpack("<BbB", data)
    battery = batt if 0 <= batt <= 100 else None
    rssi_val = rssi if rssi != 0 else None
    return battery, rssi_val, bool(flags & FLAG_CHARGING)


def pack_tool_frame(tool: str, color: int, width: float) -> bytes:
    tid = TOOL_IDS.get(tool, 0)
    w10 = max(5, min(250, int(round(width * 10))))
    return struct.pack("<BBBB", MSG_SET_TOOL, tid, max(0, min(4, int(color))), w10)


def pack_template_frame(template: str) -> bytes:
    return struct.pack("<BB", MSG_SET_TEMPLATE, TEMPLATE_IDS.get(template, 0))
