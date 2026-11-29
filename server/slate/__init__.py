"""Slate — Kindle Scribe live blackboard server package."""

from .app import SlateServer
from .model import BoardState, Page
from .protocol import (
    FLAG_BUTTON,
    FLAG_CHARGING,
    FLAG_ERASER,
    MAGIC,
    MSG_CTRL_CLEAR,
    MSG_CTRL_PAGE_NEW,
    MSG_CTRL_PAGE_NEXT,
    MSG_CTRL_PAGE_PREV,
    MSG_CTRL_PING,
    MSG_CTRL_REDO,
    MSG_CTRL_UNDO,
    MSG_DEVICE_STATUS,
    MSG_PEN_DOWN,
    MSG_PEN_LEAVE,
    MSG_PEN_MOVE,
    MSG_PEN_NEAR,
    MSG_PEN_UP,
    MSG_SET_CANVAS,
    MSG_SET_TOOL,
    PROTO_VERSION,
)
from .storage import SessionStore

__all__ = [
    "BoardState",
    "Page",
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
    "MSG_DEVICE_STATUS",
    "FLAG_ERASER",
    "FLAG_BUTTON",
    "FLAG_CHARGING",
]
