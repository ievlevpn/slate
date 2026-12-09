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
MSG_SNAP_STROKE = 0x24    # +2 byte count + count * <HHH (Kindle -> Server hold-to-snap)
MSG_MOVE_STROKES = 0x25   # +<hhH + count * <H (Kindle -> Server lasso move)
MSG_PAGE_GOTO = 0x26      # +2 byte <H (Kindle -> Server jump to page index)
MSG_PAGE_DELETE = 0x27    # +2 byte <H (Kindle -> Server delete page index; 0xFFFF = current)
MSG_REQ_OVERVIEW = 0x28   # +4 byte <HH (Kindle -> Server request page overview window: offset, limit)
MSG_EDIT_STROKES = 0x29   # +<BBH + count * <H (Kindle -> Server lasso op: 1=del, 2=recolor, 3=dup)
MSG_SYNC_PAGE = 0x30      # +4 byte len + full current page strokes (Server -> Kindle)
MSG_SYNC_BACKDROP = 0x31  # +4 byte len + compressed slide backdrop (Server -> Kindle)
MSG_SYNC_OVERVIEW = 0x32  # +4 byte len + page thumbnail cards window (Server -> Kindle)

FLAG_ERASER = 0x01
FLAG_BUTTON = 0x02
FLAG_CHARGING = 0x01
FLAG_HELLO_SHADOW = 0x01
FLAG_HELLO_COLOR = 0x02

TOOL_NAMES = {0: "pen", 1: "highlighter", 2: "eraser", 3: "marker", 4: "pencil", 6: "laser"}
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


def _norm_u16(v: float) -> int:
    return max(0, min(65535, int(round(max(0.0, min(1.0, float(v))) * 65535))))


def pack_sync_page_frame(
    page_index: int,
    page_count: int,
    template: str,
    tool: str,
    color: int,
    width: float,
    strokes: list[dict],
    page_aspect: float | None = None,
    ack_pen_ms: int = 0,
) -> bytes:
    """Pack current page state & strokes for Server -> Kindle hydration."""
    capped_strokes = strokes[:4000]
    w10 = max(5, min(250, int(round(width * 10))))
    payload = bytearray(
        struct.pack(
            "<HHBBBBH",
            max(0, min(65535, page_index)),
            max(1, min(65535, page_count)),
            TEMPLATE_IDS.get(template, 0),
            TOOL_IDS.get(tool, 0),
            max(0, min(4, int(color))),
            w10,
            len(capped_strokes),
        )
    )
    for s in capped_strokes:
        pts = s.get("points") or []
        if len(pts) > 6000:
            # Downsample extreme single strokes gently if ever needed
            step = max(1, len(pts) // 6000)
            pts = pts[::step]
        sw10 = max(5, min(250, int(round(float(s.get("width", 2.8)) * 10))))
        payload.extend(
            struct.pack(
                "<BBBH",
                TOOL_IDS.get(s.get("tool", "pen"), 0),
                max(0, min(4, int(s.get("color", 0)))),
                sw10,
                len(pts),
            )
        )
        for pt in pts:
            p_val = pt[2] if len(pt) > 2 else 0.65
            payload.extend(struct.pack("<HHH", _norm_u16(pt[0]), _norm_u16(pt[1]), _norm_u16(p_val)))
    # Backward-compatible footer:
    #   magic 0xA5, flags (0x01=aspect, 0x02=ack_pen_ms u64), uint16 aspect_x1000 (0=auto), [uint64 ack_pen_ms]
    aspect_x1000 = 0
    if isinstance(page_aspect, (int, float)) and 0.35 <= float(page_aspect) <= 3.0:
        aspect_x1000 = max(350, min(3000, int(round(float(page_aspect) * 1000))))
    footer_flags = 0x01 | 0x02
    payload.extend(struct.pack("<BBHQ", 0xA5, footer_flags, aspect_x1000, max(0, int(ack_pen_ms))))
    return struct.pack("<BI", MSG_SYNC_PAGE, len(payload)) + bytes(payload)


def pack_sync_backdrop_frame(
    width: int = 0, height: int = 0, channels: int = 0, compressed: bytes = b""
) -> bytes:
    """Pack a compressed slide backdrop (or empty 0-length clear) for Server -> Kindle."""
    if not compressed or width <= 0 or height <= 0 or channels not in (1, 3):
        return struct.pack("<BI", MSG_SYNC_BACKDROP, 0)
    payload = struct.pack("<HHB", width, height, channels) + compressed
    return struct.pack("<BI", MSG_SYNC_BACKDROP, len(payload)) + payload


def _downsample_points_u8(pts: list, max_pts: int = 40) -> list[tuple[int, int]]:
    n = len(pts)
    if n == 0:
        return []
    if n <= max_pts:
        indices = range(n)
    else:
        step = (n - 1) / float(max_pts - 1)
        indices = [int(round(i * step)) for i in range(max_pts)]
    out: list[tuple[int, int]] = []
    for idx in indices:
        pt = pts[idx]
        ux = max(0, min(255, int(round(max(0.0, min(1.0, float(pt[0]))) * 255))))
        uy = max(0, min(255, int(round(max(0.0, min(1.0, float(pt[1]))) * 255))))
        if not out or out[-1] != (ux, uy):
            out.append((ux, uy))
    return out


def pack_sync_overview_frame(
    total_pages: int,
    current_index: int,
    offset: int,
    cards: list[dict],
) -> bytes:
    """Pack a window of lightweight page preview cards for Kindle Page Overview."""
    payload = bytearray(
        struct.pack(
            "<HHHH",
            max(1, min(65535, total_pages)),
            max(0, min(65535, current_index)),
            max(0, min(65535, offset)),
            len(cards),
        )
    )
    for card in cards:
        pidx = max(0, min(65535, int(card["index"])))
        flags = int(card.get("flags", 0)) & 0xFF
        raw_label = str(card.get("label") or "").encode("ascii", errors="ignore")[:32]
        strokes = (card.get("strokes") or [])[:200]
        payload.extend(struct.pack("<HBBH", pidx, flags, len(raw_label), len(strokes)))
        if raw_label:
            payload.extend(raw_label)
        for s in strokes:
            pts_u8 = _downsample_points_u8(s.get("points") or [], max_pts=40)
            payload.extend(
                struct.pack(
                    "<BBH",
                    TOOL_IDS.get(s.get("tool", "pen"), 0),
                    max(0, min(4, int(s.get("color", 0)))),
                    len(pts_u8),
                )
            )
            for ux, uy in pts_u8:
                payload.append(ux)
                payload.append(uy)
        thumb = card.get("thumb")
        if thumb and thumb[3] and thumb[0] > 0 and thumb[1] > 0 and thumb[2] in (1, 3):
            tw, th, tch, tz = thumb
            payload.extend(struct.pack("<HHBI", tw, th, tch, len(tz)))
            payload.extend(tz)
        else:
            payload.extend(struct.pack("<HHBI", 0, 0, 0, 0))
    return struct.pack("<BI", MSG_SYNC_OVERVIEW, len(payload)) + bytes(payload)


def unpack_snap_points(data: bytes) -> list[list[float]]:
    pts: list[list[float]] = []
    for off in range(0, len(data) - 5, 6):
        ux, uy, up = struct.unpack_from("<HHH", data, off)
        pts.append([ux / 65535.0, uy / 65535.0, up / 65535.0])
    return pts
