"""Authoritative multi-page board model, history, erasers, crop filter, and view state."""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from typing import Any

from .protocol import (
    FLAG_BUTTON,
    FLAG_ERASER,
    MSG_PEN_DOWN,
    MSG_PEN_LEAVE,
    MSG_PEN_MOVE,
    MSG_PEN_NEAR,
    MSG_PEN_UP,
)

VALID_THEMES = ("slate", "chalkboard", "midnight", "paper")
VALID_TEMPLATES = ("blank", "ruled", "dots", "graph")


def _dist_point_to_segment_sq(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-12:
        return (px - ax) ** 2 + (py - ay) ** 2
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
    cx = ax + t * dx
    cy = ay + t * dy
    return (px - cx) ** 2 + (py - cy) ** 2


def _stroke_bbox(stroke: dict[str, Any]) -> tuple[float, float, float, float] | None:
    pts = stroke.get("points") or []
    if not pts:
        return None
    min_x = max_x = pts[0][0]
    min_y = max_y = pts[0][1]
    for pt in pts:
        px, py = pt[0], pt[1]
        if px < min_x:
            min_x = px
        elif px > max_x:
            max_x = px
        if py < min_y:
            min_y = py
        elif py > max_y:
            max_y = py
    return (min_x, min_y, max_x, max_y)


def _stroke_hit_test(
    stroke: dict[str, Any],
    x: float,
    y: float,
    radius: float,
    bbox: tuple[float, float, float, float] | None = None,
) -> bool:
    pts = stroke.get("points") or []
    if not pts:
        return False
    if bbox is not None:
        if x < bbox[0] - radius or x > bbox[2] + radius or y < bbox[1] - radius or y > bbox[3] + radius:
            return False
    r_sq = radius * radius
    if len(pts) == 1:
        return (pts[0][0] - x) ** 2 + (pts[0][1] - y) ** 2 <= r_sq
    for i in range(len(pts) - 1):
        if _dist_point_to_segment_sq(x, y, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) <= r_sq:
            return True
    return False


def _split_stroke_by_eraser(
    stroke: dict[str, Any],
    x: float,
    y: float,
    radius: float,
    bbox: tuple[float, float, float, float] | None = None,
) -> list[list[list[float]]] | None:
    """Return surviving point runs after removing points within `radius` of (x, y).

    Returns None if the stroke is untouched.
    """
    pts = stroke.get("points") or []
    if not pts:
        return None
    if not _stroke_hit_test(stroke, x, y, radius, bbox=bbox):
        return None

    r_sq = radius * radius
    runs: list[list[list[float]]] = []
    current: list[list[float]] = []

    for i, pt in enumerate(pts):
        inside = (pt[0] - x) ** 2 + (pt[1] - y) ** 2 <= r_sq
        if inside:
            if len(current) >= 2:
                runs.append(current)
            current = []
        else:
            # Also break if the segment connecting previous kept point to pt crossed the eraser
            if current and _dist_point_to_segment_sq(x, y, current[-1][0], current[-1][1], pt[0], pt[1]) <= r_sq:
                if len(current) >= 2:
                    runs.append(current)
                current = [pt]
            else:
                current.append(pt)
    if len(current) >= 2 or (len(pts) == 1 and len(current) == 1):
        runs.append(current)
    return runs


def default_view_settings() -> dict[str, Any]:
    return {
        "theme": "slate",
        "template": "blank",
        "rotation": 0,
        "dualBoard": False,
        "eraserMode": "stroke",
        "shapeAssist": False,
        "stageHoverDot": True,
        "chalkifySlides": False,
        "crop": {"top": 0.0, "bottom": 0.0, "left": 0.0, "right": 0.0},
    }


@dataclass
class Page:
    page_id: int
    strokes: list[dict[str, Any]] = field(default_factory=list)
    backdrop: str | None = None
    bookmark: str | None = None
    layers: list[dict[str, Any]] = field(default_factory=list)
    aspect: float | None = None  # width/height when locked; None = follow live device orientation
    undo_stack: list[dict[str, Any]] = field(default_factory=list)
    redo_stack: list[dict[str, Any]] = field(default_factory=list)

    def to_wire(self) -> dict[str, Any]:
        return {
            "id": self.page_id,
            "strokes": self.strokes,
            "backdrop": self.backdrop,
            "bookmark": self.bookmark,
            "layers": self.layers,
            "aspect": self.aspect,
            "canUndo": len(self.undo_stack) > 0,
            "canRedo": len(self.redo_stack) > 0,
        }

    def to_storage(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.page_id,
            "strokes": list(self.strokes),
            "backdrop": self.backdrop,
        }
        if self.bookmark:
            d["bookmark"] = self.bookmark
        if self.layers:
            d["layers"] = [dict(ly) for ly in self.layers]
        if self.aspect is not None:
            d["aspect"] = self.aspect
        return d


class BoardState:
    """Authoritative multi-page lecture state synced across Presenter and Stage."""

    def __init__(self, session_id: str | None = None, title: str | None = None) -> None:
        now = int(time.time())
        self.session_id: str = session_id or time.strftime("lec-%Y%m%d-%H%M%S")
        self.title: str = title or time.strftime("Lecture — %b %d, %H:%M")
        self.created_at: int = now
        self.updated_at: int = now

        self._next_page_id = 1
        self._next_stroke_id = 1
        self._next_layer_id = 1
        self.pages: list[Page] = [self._make_page()]
        self.current_index: int = 0
        self.pinned_page_index: int | None = None

        self.tool: str = "pen"
        self.color: int = 0
        self.width: float = 2.8
        self.eraser_radius: float = 0.018

        self.view: dict[str, Any] = default_view_settings()

        self.active_stroke: dict[str, Any] | None = None
        self._active_stroke_prev_aspect: float | None = None
        self.active_erasing: bool = False
        self._ignored_stroke: bool = False
        self._hover_laser_active: bool = False
        self._erase_before_strokes: list[dict[str, Any]] | None = None
        self._erase_mutated: bool = False
        self._last_deleted_page: tuple[int, Page, int | None] | None = None
        self._stroke_bboxes: dict[int, tuple[int, tuple[float, float, float, float]]] = {}

        self.device: dict[str, Any] = {
            "connected": False,
            "name": "",
            "width": 1860,
            "height": 2480,
            "maxPressure": 4095,
            "shadow": True,
            "events": 0,
            "battery": None,
            "charging": False,
            "rssi": None,
        }
        self.dirty: bool = False

    def _touch(self) -> None:
        self.updated_at = int(time.time())
        self.dirty = True

    def _make_page(self, backdrop: str | None = None, aspect: float | None = None) -> Page:
        p = Page(page_id=self._next_page_id, backdrop=backdrop, aspect=aspect)
        self._next_page_id += 1
        return p

    def current_device_aspect(self) -> float:
        dw = max(1, int(self.device.get("width", 1860)))
        dh = max(1, int(self.device.get("height", 2480)))
        return round(max(0.35, min(3.0, dw / dh)), 4)

    def page_aspect(self, page: Page | None = None) -> float:
        p = self.page if page is None else page
        if p.aspect is not None and 0.35 <= p.aspect <= 3.0:
            return p.aspect
        return self.current_device_aspect()

    def _stamp_page_aspect(self, page: Page | None = None) -> float:
        p = self.page if page is None else page
        if p.aspect is None:
            p.aspect = self.current_device_aspect()
        return p.aspect

    @property
    def page(self) -> Page:
        return self.pages[self.current_index]

    @property
    def left_page_index(self) -> int | None:
        if (
            self.pinned_page_index is not None
            and 0 <= self.pinned_page_index < len(self.pages)
            and self.pinned_page_index != self.current_index
        ):
            return self.pinned_page_index
        if self.current_index > 0:
            return self.current_index - 1
        return None

    @property
    def prev_page(self) -> Page | None:
        idx = self.left_page_index
        return self.pages[idx] if idx is not None else None

    def _in_crop_margin(self, x: float, y: float) -> bool:
        crop = self.view.get("crop") or {}
        top = float(crop.get("top", 0.0))
        bottom = float(crop.get("bottom", 0.0))
        left = float(crop.get("left", 0.0))
        right = float(crop.get("right", 0.0))
        return y < top or y > (1.0 - bottom) or x < left or x > (1.0 - right)

    def to_storage(self) -> dict[str, Any]:
        return {
            "id": self.session_id,
            "title": self.title,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "currentIndex": self.current_index,
            "pinnedPageIndex": self.pinned_page_index,
            "view": copy.deepcopy(self.view),
            "pages": [p.to_storage() for p in self.pages],
        }

    def load_from_storage(self, data: dict[str, Any]) -> None:
        self.active_stroke = None
        self._last_deleted_page = None
        self.active_erasing = False
        self._ignored_stroke = False
        self._erase_before_strokes = None
        self._erase_mutated = False

        self.session_id = str(data.get("id") or self.session_id)
        self.title = str(data.get("title") or "Untitled Lecture")
        self.created_at = int(data.get("createdAt") or time.time())
        self.updated_at = int(data.get("updatedAt") or time.time())

        view = default_view_settings()
        saved_view = data.get("view") or {}
        if isinstance(saved_view, dict):
            for k in (
                "theme",
                "template",
                "rotation",
                "dualBoard",
                "eraserMode",
                "shapeAssist",
                "stageHoverDot",
                "chalkifySlides",
            ):
                if k in saved_view:
                    view[k] = saved_view[k]
            if isinstance(saved_view.get("crop"), dict):
                for side in ("top", "bottom", "left", "right"):
                    view["crop"][side] = max(0.0, min(0.35, float(saved_view["crop"].get(side, 0.0))))
        self.view = view

        loaded_pages: list[Page] = []
        max_pid = 0
        max_sid = 0
        max_lid = 0
        for raw_p in data.get("pages") or []:
            pid = int(raw_p.get("id") or (max_pid + 1))
            max_pid = max(max_pid, pid)
            strokes = list(raw_p.get("strokes") or [])
            for s in strokes:
                max_sid = max(max_sid, int(s.get("id", 0)))
            layers = list(raw_p.get("layers") or [])
            for ly in layers:
                max_lid = max(max_lid, int(ly.get("id", 0)))
            bm = raw_p.get("bookmark")
            bm_str = str(bm).strip()[:80] if bm else None
            raw_aspect = raw_p.get("aspect")
            aspect_val: float | None = None
            if isinstance(raw_aspect, (int, float)) and 0.35 <= float(raw_aspect) <= 3.0:
                aspect_val = round(float(raw_aspect), 4)
            elif "aspect" not in raw_p and (strokes or layers or raw_p.get("backdrop")):
                # Legacy pages saved before per-page orientation were written in portrait
                # on Kindle Scribe (~1860x2376 / 1986x2544 => 0.78). Preserve portrait so
                # switching to landscape never stretches existing notes!
                aspect_val = 0.78
            loaded_pages.append(
                Page(
                    page_id=pid,
                    strokes=strokes,
                    backdrop=raw_p.get("backdrop"),
                    bookmark=bm_str or None,
                    layers=layers,
                    aspect=aspect_val,
                )
            )

        if not loaded_pages:
            loaded_pages = [Page(page_id=1)]
            max_pid = 1

        self.pages = loaded_pages
        self._next_page_id = max_pid + 1
        self._next_stroke_id = max_sid + 1
        self._next_layer_id = max_lid + 1
        idx = int(data.get("currentIndex", 0))
        self.current_index = max(0, min(len(self.pages) - 1, idx))
        raw_pin = data.get("pinnedPageIndex")
        if isinstance(raw_pin, int) and 0 <= raw_pin < len(self.pages):
            self.pinned_page_index = raw_pin
        else:
            self.pinned_page_index = None
        self.dirty = False

    def snapshot(self) -> dict[str, Any]:
        return {
            "type": "snapshot",
            "session": {
                "id": self.session_id,
                "title": self.title,
                "createdAt": self.created_at,
                "updatedAt": self.updated_at,
            },
            "device": dict(self.device),
            "tool": {"tool": self.tool, "color": self.color, "width": self.width},
            "view": copy.deepcopy(self.view),
            "pageIndex": self.current_index,
            "pageCount": len(self.pages),
            "pinnedPageIndex": self.pinned_page_index,
            "leftPageIndex": self.left_page_index,
            "page": self.page.to_wire(),
            "prevPage": self.prev_page.to_wire() if self.prev_page else None,
            "pages": [p.to_wire() for p in self.pages],
            "activeStroke": self.active_stroke,
        }

    def _page_event(self, slide_dir: int = 0) -> dict[str, Any]:
        return {
            "type": "page_state",
            "pageIndex": self.current_index,
            "pageCount": len(self.pages),
            "pinnedPageIndex": self.pinned_page_index,
            "leftPageIndex": self.left_page_index,
            "page": self.page.to_wire(),
            "prevPage": self.prev_page.to_wire() if self.prev_page else None,
            "pages": [p.to_wire() for p in self.pages],
            "slideDir": slide_dir,
        }

    def set_device_connected(
        self, name: str, width: int, height: int, max_pressure: int, shadow: bool, color: bool = True
    ) -> dict[str, Any]:
        self.device = {
            "connected": True,
            "name": name or "Kindle Scribe",
            "width": max(1, width),
            "height": max(1, height),
            "maxPressure": max_pressure,
            "shadow": shadow,
            "color": bool(color),
            "events": 0,
            "battery": self.device.get("battery"),
            "charging": bool(self.device.get("charging", False)),
            "rssi": self.device.get("rssi"),
        }
        return {"type": "device", "device": dict(self.device)}

    def set_device_canvas(self, width: int, height: int) -> dict[str, Any]:
        self.device["width"] = max(1, width)
        self.device["height"] = max(1, height)
        return {"type": "device", "device": dict(self.device)}

    def set_device_status(
        self, battery: int | None, rssi: int | None, charging: bool
    ) -> dict[str, Any]:
        self.device["battery"] = battery
        self.device["rssi"] = rssi
        self.device["charging"] = charging
        return {"type": "device", "device": dict(self.device)}

    def set_device_disconnected(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if self.active_stroke is not None:
            out.extend(self._finish_stroke())
        if self.active_erasing:
            out.extend(self._finish_erase())
        self._ignored_stroke = False
        self.device["connected"] = False
        out.append({"type": "hover_leave"})
        out.append({"type": "device", "device": dict(self.device)})
        return out

    def set_tool(
        self,
        tool: str | None = None,
        color: int | None = None,
        width: float | None = None,
    ) -> dict[str, Any]:
        if tool in ("pen", "marker", "pencil", "highlighter", "eraser", "laser"):
            self.tool = tool
        if color is not None:
            self.color = max(0, min(4, int(color)))
        if width is not None:
            self.width = max(0.8, min(24.0, float(width)))
        return {
            "type": "tool",
            "tool": {"tool": self.tool, "color": self.color, "width": self.width},
        }

    def update_view(self, patch: dict[str, Any]) -> dict[str, Any]:
        if patch.get("theme") in VALID_THEMES:
            self.view["theme"] = patch["theme"]
        if patch.get("template") in VALID_TEMPLATES:
            self.view["template"] = patch["template"]
        if "rotation" in patch:
            self.view["rotation"] = int(patch["rotation"]) % 4
        if "dualBoard" in patch:
            self.view["dualBoard"] = bool(patch["dualBoard"])
        if patch.get("eraserMode") in ("stroke", "precision"):
            self.view["eraserMode"] = patch["eraserMode"]
        if "shapeAssist" in patch:
            self.view["shapeAssist"] = bool(patch["shapeAssist"])
        if "stageHoverDot" in patch:
            self.view["stageHoverDot"] = bool(patch["stageHoverDot"])
        if "chalkifySlides" in patch:
            self.view["chalkifySlides"] = bool(patch["chalkifySlides"])
        if isinstance(patch.get("crop"), dict):
            for side in ("top", "bottom", "left", "right"):
                if side in patch["crop"]:
                    val = max(0.0, min(0.35, float(patch["crop"][side])))
                    self.view["crop"][side] = round(val, 4)
        self._touch()
        return {"type": "view", "view": copy.deepcopy(self.view)}

    def _push_undo(self, action: dict[str, Any]) -> None:
        self.page.undo_stack.append(action)
        if len(self.page.undo_stack) > 100:
            del self.page.undo_stack[:-100]
        self.page.redo_stack.clear()

    def _finish_stroke(self) -> list[dict[str, Any]]:
        s = self.active_stroke
        prev_aspect = self._active_stroke_prev_aspect
        self.active_stroke = None
        self._active_stroke_prev_aspect = None
        if s is None or not s["points"]:
            return []
        if self.page.aspect is None:
            self.page.aspect = self.current_device_aspect()
        self.page.strokes.append(s)
        self._push_undo(
            {
                "op": "add",
                "stroke": s,
                "prev_aspect": prev_aspect,
                "after_aspect": self.page.aspect,
            }
        )
        self._touch()
        return [
            {
                "type": "stroke_end",
                "id": s["id"],
                "pageIndex": self.current_index,
                "pageAspect": self.page.aspect,
                "canUndo": True,
                "canRedo": False,
            }
        ]

    def _finish_erase(self) -> list[dict[str, Any]]:
        self.active_erasing = False
        before = self._erase_before_strokes
        mutated = self._erase_mutated
        self._erase_before_strokes = None
        self._erase_mutated = False
        if not mutated or before is None:
            return []
        prev_aspect = self.page.aspect
        aspect_unlocked = False
        if not self.page.strokes and not self.page.backdrop and not self.page.layers and prev_aspect is not None:
            self.page.aspect = None
            aspect_unlocked = True
        self._push_undo(
            {
                "op": "replace_page_strokes",
                "before": before,
                "after": list(self.page.strokes),
                "prev_aspect": prev_aspect,
                "after_aspect": self.page.aspect,
            }
        )
        self._touch()
        if aspect_unlocked:
            return [self._page_event()]
        return [{"type": "history", "canUndo": True, "canRedo": False}]

    def _get_stroke_bbox(self, stroke: dict[str, Any]) -> tuple[float, float, float, float] | None:
        pts = stroke.get("points") or []
        if not pts:
            return None
        key = id(pts)
        sid = int(stroke.get("id", 0))
        cached = self._stroke_bboxes.get(sid)
        if cached is not None and cached[0] == key:
            return cached[1]
        bbox = _stroke_bbox(stroke)
        if bbox is not None:
            if len(self._stroke_bboxes) > 8192:
                self._stroke_bboxes.clear()
            self._stroke_bboxes[sid] = (key, bbox)
        return bbox

    def _erase_at(self, x: float, y: float) -> list[dict[str, Any]]:
        mode = self.view.get("eraserMode", "stroke")
        if mode == "precision":
            new_strokes: list[dict[str, Any]] = []
            changed = False
            for s in self.page.strokes:
                runs = _split_stroke_by_eraser(
                    s, x, y, self.eraser_radius, bbox=self._get_stroke_bbox(s)
                )
                if runs is None:
                    new_strokes.append(s)
                else:
                    changed = True
                    for run in runs:
                        sid = self._next_stroke_id
                        self._next_stroke_id += 1
                        new_strokes.append(
                            {
                                "id": sid,
                                "tool": s["tool"],
                                "color": s["color"],
                                "width": s["width"],
                                "points": run,
                            }
                        )
            if not changed:
                return []
            self._erase_mutated = True
            self.page.strokes = new_strokes
            return [
                {
                    "type": "strokes_replaced",
                    "pageIndex": self.current_index,
                    "strokes": self.page.strokes,
                }
            ]

        removed_ids: list[int] = []
        kept: list[dict[str, Any]] = []
        for s in self.page.strokes:
            if _stroke_hit_test(s, x, y, self.eraser_radius, bbox=self._get_stroke_bbox(s)):
                removed_ids.append(s["id"])
            else:
                kept.append(s)
        if not removed_ids:
            return []
        self._erase_mutated = True
        self.page.strokes = kept
        return [{"type": "erase_strokes", "ids": removed_ids, "pageIndex": self.current_index}]

    def snap_stroke(self, stroke_id: int, new_points: list[list[float]]) -> list[dict[str, Any]]:
        """Replace a recently completed stroke with snapped geometric shape points."""
        if not new_points:
            return []
        clean_pts = [
            [
                round(max(0.0, min(1.0, float(p[0]))), 5),
                round(max(0.0, min(1.0, float(p[1]))), 5),
                round(max(0.05, min(1.0, float(p[2] if len(p) > 2 else 0.65))), 4),
            ]
            for p in new_points
        ]
        for idx, s in enumerate(self.page.strokes):
            if s["id"] == stroke_id:
                updated = dict(s)
                updated["points"] = clean_pts
                updated["snapped"] = True
                self.page.strokes[idx] = updated
                # Also update matching undo record if it's the latest op
                if self.page.undo_stack and self.page.undo_stack[-1].get("op") == "add":
                    if self.page.undo_stack[-1]["stroke"]["id"] == stroke_id:
                        self.page.undo_stack[-1]["stroke"] = updated
                self._touch()
                return [
                    {
                        "type": "strokes_replaced",
                        "pageIndex": self.current_index,
                        "strokes": self.page.strokes,
                    }
                ]
        return []

    def snap_last_stroke(self, new_points: list[list[float]]) -> list[dict[str, Any]]:
        """Replace the most recently completed stroke on the current page (Kindle hold-to-snap)."""
        if self.active_stroke is not None:
            self._finish_stroke()
        if not self.page.strokes:
            return []
        return self.snap_stroke(int(self.page.strokes[-1]["id"]), new_points)

    def move_strokes(self, indices: list[int], dx: float, dy: float) -> list[dict[str, Any]]:
        """Translate selected strokes on the current page by normalized (dx, dy) with undo support."""
        if self.active_stroke is not None:
            self._finish_stroke()
        if not indices or (abs(dx) < 1e-6 and abs(dy) < 1e-6):
            return []
        dx = max(-1.0, min(1.0, float(dx)))
        dy = max(-1.0, min(1.0, float(dy)))
        valid = {i for i in indices if 0 <= i < len(self.page.strokes)}
        if not valid:
            return []
        before = list(self.page.strokes)
        after = list(self.page.strokes)
        for i in valid:
            s = dict(after[i])
            s["points"] = [
                [
                    round(max(0.0, min(1.0, float(p[0]) + dx)), 5),
                    round(max(0.0, min(1.0, float(p[1]) + dy)), 5),
                    p[2] if len(p) > 2 else 0.65,
                ]
                for p in (s.get("points") or [])
            ]
            after[i] = s
        prev_aspect = self.page.aspect
        self.page.strokes = after
        if not self.page.strokes and not self.page.backdrop and not self.page.layers:
            self.page.aspect = None
        self._push_undo(
            {
                "op": "replace_page_strokes",
                "before": before,
                "after": list(after),
                "prev_aspect": prev_aspect,
                "after_aspect": self.page.aspect,
            }
        )
        self._touch()
        return [self._page_event()]

    def edit_strokes(self, op: int, arg: int, indices: list[int]) -> list[dict[str, Any]]:
        """Batch edit selected strokes on the current page: 1=delete, 2=recolor, 3=duplicate."""
        if self.active_stroke is not None:
            self._finish_stroke()
        valid = sorted({int(i) for i in indices if 0 <= int(i) < len(self.page.strokes)})
        if not valid:
            return []
        before = list(self.page.strokes)
        if op == 1:
            valid_set = set(valid)
            after = [s for idx, s in enumerate(before) if idx not in valid_set]
        elif op == 2:
            col = max(0, min(4, int(arg)))
            after = list(before)
            for idx in valid:
                ns = dict(after[idx])
                ns["color"] = col
                after[idx] = ns
        elif op == 3:
            after = list(before)
            dx, dy = 0.035, 0.035
            for idx in valid:
                src = before[idx]
                ns = copy.deepcopy(src)
                ns["id"] = self._next_stroke_id
                self._next_stroke_id += 1
                ns["points"] = [
                    [
                        round(max(0.0, min(1.0, float(p[0]) + dx)), 5),
                        round(max(0.0, min(1.0, float(p[1]) + dy)), 5),
                        p[2] if len(p) > 2 else 0.65,
                    ]
                    for p in (src.get("points") or [])
                ]
                after.append(ns)
        else:
            return []
        prev_aspect = self.page.aspect
        self.page.strokes = after
        if not self.page.strokes and not self.page.backdrop and not self.page.layers:
            self.page.aspect = None
        self._push_undo(
            {
                "op": "replace_page_strokes",
                "before": before,
                "after": list(after),
                "prev_aspect": prev_aspect,
                "after_aspect": self.page.aspect,
            }
        )
        self._touch()
        return [self._page_event()]

    def handle_pen(
        self,
        msg_type: int,
        x: float,
        y: float,
        pressure: float,
        flags: int,
        t_ms: int,
        count_device_event: bool = True,
        force_laser: bool = False,
    ) -> list[dict[str, Any]]:
        if count_device_event:
            self.device["events"] = int(self.device.get("events", 0)) + 1

        x = round(max(0.0, min(1.0, x)), 5)
        y = round(max(0.0, min(1.0, y)), 5)
        pressure = round(max(0.0, min(1.0, pressure)), 4)
        is_eraser = bool(flags & FLAG_ERASER) or (self.tool == "eraser")
        is_button = bool(flags & FLAG_BUTTON)
        is_laser_tool = (force_laser or self.tool == "laser") and not is_eraser

        if is_laser_tool:
            if msg_type == MSG_PEN_NEAR:
                if is_button:
                    phase = "move" if self._hover_laser_active else "start"
                    self._hover_laser_active = True
                    return [
                        {
                            "type": "hover",
                            "x": x,
                            "y": y,
                            "eraser": False,
                            "laser": True,
                            "laserDraw": True,
                            "laserPhase": phase,
                            "t": t_ms,
                        }
                    ]
                out_l: list[dict[str, Any]] = []
                if self._hover_laser_active:
                    self._hover_laser_active = False
                    out_l.append({"type": "laser_end"})
                out_l.append(
                    {"type": "hover", "x": x, "y": y, "eraser": False, "laser": True, "laserDraw": False, "t": t_ms}
                )
                return out_l
            if msg_type == MSG_PEN_DOWN:
                self._hover_laser_active = True
                return [
                    {
                        "type": "hover",
                        "x": x,
                        "y": y,
                        "eraser": False,
                        "laser": True,
                        "laserDraw": True,
                        "laserPhase": "start",
                        "t": t_ms,
                    }
                ]
            if msg_type == MSG_PEN_MOVE:
                phase = "move" if self._hover_laser_active else "start"
                self._hover_laser_active = True
                return [
                    {
                        "type": "hover",
                        "x": x,
                        "y": y,
                        "eraser": False,
                        "laser": True,
                        "laserDraw": True,
                        "laserPhase": phase,
                        "t": t_ms,
                    }
                ]
            if msg_type == MSG_PEN_UP:
                self._hover_laser_active = False
                return [{"type": "laser_end"}]
            if msg_type == MSG_PEN_LEAVE:
                self._hover_laser_active = False
                return [{"type": "laser_end"}, {"type": "hover_leave"}]
            return []

        if msg_type == MSG_PEN_NEAR:
            if count_device_event and self._in_crop_margin(x, y) and not is_button:
                out_n: list[dict[str, Any]] = []
                if self._hover_laser_active:
                    self._hover_laser_active = False
                    out_n.append({"type": "laser_end"})
                out_n.append({"type": "hover_leave"})
                return out_n
            laser_now = is_button and not is_eraser
            out_n = []
            if laser_now:
                phase = "move" if self._hover_laser_active else "start"
                self._hover_laser_active = True
                out_n.append(
                    {
                        "type": "hover",
                        "x": x,
                        "y": y,
                        "eraser": False,
                        "laser": True,
                        "laserDraw": True,
                        "laserPhase": phase,
                        "t": t_ms,
                    }
                )
            else:
                if self._hover_laser_active:
                    self._hover_laser_active = False
                    out_n.append({"type": "laser_end"})
                out_n.append({"type": "hover", "x": x, "y": y, "eraser": is_eraser, "laser": False, "t": t_ms})
            return out_n

        if msg_type == MSG_PEN_LEAVE:
            self._ignored_stroke = False
            out: list[dict[str, Any]] = []
            if self._hover_laser_active:
                self._hover_laser_active = False
                out.append({"type": "laser_end"})
            if self.active_stroke is not None:
                out.extend(self._finish_stroke())
            if self.active_erasing:
                out.extend(self._finish_erase())
            out.append({"type": "hover_leave"})
            return out

        if msg_type == MSG_PEN_DOWN:
            out = []
            if self.active_stroke is not None:
                out.extend(self._finish_stroke())
            if self.active_erasing:
                out.extend(self._finish_erase())

            # Ignore Kindle Notebook system toolbar taps inside crop margin
            if count_device_event and self._in_crop_margin(x, y):
                self._ignored_stroke = True
                return out
            self._ignored_stroke = False

            if is_eraser:
                self.active_erasing = True
                self._erase_before_strokes = list(self.page.strokes)
                self._erase_mutated = False
                out.append({"type": "hover", "x": x, "y": y, "eraser": True, "laser": False, "t": t_ms})
                out.extend(self._erase_at(x, y))
                return out

            stroke_id = self._next_stroke_id
            self._next_stroke_id += 1
            if is_button:
                # Holding stylus side button while touching glass -> instant Highlighter!
                stroke_tool = "highlighter"
                stroke_color = 2 if self.color == 0 else self.color
            else:
                stroke_tool = self.tool if self.tool in ("pen", "marker", "pencil", "highlighter") else "pen"
                stroke_color = self.color
            stroke = {
                "id": stroke_id,
                "tool": stroke_tool,
                "color": stroke_color,
                "width": self.width,
                "points": [[x, y, pressure]],
            }
            self._active_stroke_prev_aspect = self.page.aspect
            if self.page.aspect is None:
                self.page.aspect = self.current_device_aspect()
            self.active_stroke = stroke
            out.append(
                {
                    "type": "stroke_start",
                    "stroke": stroke,
                    "pageIndex": self.current_index,
                    "pageAspect": self.page.aspect,
                }
            )
            return out

        if msg_type == MSG_PEN_MOVE:
            if self._ignored_stroke:
                return []
            if self.active_erasing or (is_eraser and self.active_stroke is None):
                if not self.active_erasing:
                    self.active_erasing = True
                    self._erase_before_strokes = list(self.page.strokes)
                    self._erase_mutated = False
                out = [{"type": "hover", "x": x, "y": y, "eraser": True, "laser": False, "t": t_ms}]
                out.extend(self._erase_at(x, y))
                return out
            if self.active_stroke is None:
                return self.handle_pen(
                    MSG_PEN_DOWN, x, y, pressure, flags, t_ms, count_device_event=count_device_event
                )
            pts = self.active_stroke["points"]
            if pts:
                lx, ly, _ = pts[-1]
                if (x - lx) ** 2 + (y - ly) ** 2 < 1e-8:
                    return []
            pts.append([x, y, pressure])
            return [
                {
                    "type": "stroke_pt",
                    "id": self.active_stroke["id"],
                    "pt": [x, y, pressure],
                    "pageIndex": self.current_index,
                }
            ]

        if msg_type == MSG_PEN_UP:
            if self._ignored_stroke:
                self._ignored_stroke = False
                return []
            out = []
            if self.active_stroke is not None:
                out.extend(self._finish_stroke())
            if self.active_erasing:
                out.extend(self._finish_erase())
            return out

        return []

    def undo(self) -> list[dict[str, Any]]:
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        if not self.page.undo_stack:
            return []
        action = self.page.undo_stack.pop()
        op = action["op"]
        if op == "add":
            sid = action["stroke"]["id"]
            self.page.strokes = [s for s in self.page.strokes if s["id"] != sid]
            if not self.page.strokes and not self.page.backdrop and not self.page.layers and "prev_aspect" in action:
                self.page.aspect = action["prev_aspect"]
        elif op == "replace_page_strokes":
            self.page.strokes = list(action["before"])
            if "prev_aspect" in action:
                self.page.aspect = action["prev_aspect"]
        elif op == "clear":
            self.page.strokes = list(action["strokes"])
            if "prev_aspect" in action:
                self.page.aspect = action["prev_aspect"]
        self.page.redo_stack.append(action)
        self._touch()
        return [self._page_event()]

    def redo(self) -> list[dict[str, Any]]:
        if not self.page.redo_stack:
            return []
        action = self.page.redo_stack.pop()
        op = action["op"]
        if op == "add":
            self.page.strokes.append(action["stroke"])
            if self.page.aspect is None and "after_aspect" in action:
                self.page.aspect = action["after_aspect"]
        elif op == "replace_page_strokes":
            self.page.strokes = list(action["after"])
            if "after_aspect" in action:
                self.page.aspect = action["after_aspect"]
        elif op == "clear":
            self.page.strokes = []
            if not self.page.backdrop and not self.page.layers:
                self.page.aspect = None
        self.page.undo_stack.append(action)
        self._touch()
        return [self._page_event()]

    def clear_page(self) -> list[dict[str, Any]]:
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        if not self.page.strokes:
            return []
        self._push_undo(
            {
                "op": "clear",
                "strokes": list(self.page.strokes),
                "prev_aspect": self.page.aspect,
            }
        )
        self.page.strokes = []
        if not self.page.backdrop and not self.page.layers:
            self.page.aspect = None
        self._touch()
        ev = self._page_event()
        ev["reason"] = "clear"
        return [ev]

    def switch_page(self, target_index: int) -> list[dict[str, Any]]:
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        idx = max(0, min(len(self.pages) - 1, target_index))
        if idx == self.current_index:
            return []
        slide_dir = 1 if idx > self.current_index else -1
        self.current_index = idx
        self._touch()
        return [self._page_event(slide_dir=slide_dir)]

    def page_next(self) -> list[dict[str, Any]]:
        if self.current_index + 1 < len(self.pages):
            return self.switch_page(self.current_index + 1)
        return self.page_new()

    def page_prev(self) -> list[dict[str, Any]]:
        return self.switch_page(self.current_index - 1)

    def page_new(self, backdrop: str | None = None) -> list[dict[str, Any]]:
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        insert_at = self.current_index + 1
        self.pages.insert(insert_at, self._make_page(backdrop=backdrop))
        if self.pinned_page_index is not None and self.pinned_page_index >= insert_at:
            self.pinned_page_index += 1
        self.current_index += 1
        self._touch()
        return [self._page_event(slide_dir=1)]

    def duplicate_page(self, index: int | None = None) -> list[dict[str, Any]]:
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        idx = self.current_index if index is None else max(0, min(len(self.pages) - 1, index))
        src = self.pages[idx]
        cloned_strokes = []
        for s in src.strokes:
            ns = copy.deepcopy(s)
            ns["id"] = self._next_stroke_id
            self._next_stroke_id += 1
            cloned_strokes.append(ns)
        cloned_layers = []
        for ly in src.layers:
            nly = copy.deepcopy(ly)
            nly["id"] = self._next_layer_id
            self._next_layer_id += 1
            cloned_layers.append(nly)
        p = Page(
            page_id=self._next_page_id,
            strokes=cloned_strokes,
            backdrop=src.backdrop,
            bookmark=src.bookmark,
            layers=cloned_layers,
            aspect=src.aspect,
        )
        self._next_page_id += 1
        self.pages.insert(idx + 1, p)
        if self.pinned_page_index is not None and self.pinned_page_index >= idx + 1:
            self.pinned_page_index += 1
        self.current_index = idx + 1
        self._touch()
        return [self._page_event(slide_dir=1)]

    def delete_page(self, index: int | None = None) -> list[dict[str, Any]]:
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        if len(self.pages) <= 1:
            return self.clear_page()
        idx = self.current_index if index is None else max(0, min(len(self.pages) - 1, index))
        old_pin = self.pinned_page_index
        removed = self.pages.pop(idx)
        self._last_deleted_page = (idx, removed, old_pin)
        if self.pinned_page_index is not None:
            if self.pinned_page_index == idx:
                self.pinned_page_index = None
            elif self.pinned_page_index > idx:
                self.pinned_page_index -= 1
        if idx < self.current_index:
            self.current_index -= 1
        self.current_index = max(0, min(self.current_index, len(self.pages) - 1))
        self._touch()
        return [self._page_event()]

    def undo_delete_page(self) -> list[dict[str, Any]]:
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        if self._last_deleted_page is None:
            return []
        idx, page_obj, old_pin = self._last_deleted_page
        self._last_deleted_page = None
        insert_at = max(0, min(len(self.pages), idx))
        self.pages.insert(insert_at, page_obj)
        if old_pin is not None and 0 <= old_pin < len(self.pages):
            self.pinned_page_index = old_pin
        elif self.pinned_page_index is not None and self.pinned_page_index >= insert_at:
            self.pinned_page_index += 1
        self.current_index = insert_at
        self._touch()
        return [self._page_event()]

    def reorder_page(self, from_index: int, to_index: int) -> list[dict[str, Any]]:
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        n = len(self.pages)
        if n <= 1:
            return []
        src = max(0, min(n - 1, int(from_index)))
        dst = max(0, min(n - 1, int(to_index)))
        if src == dst:
            return []
        cur_page = self.pages[self.current_index]
        pin_page = (
            self.pages[self.pinned_page_index]
            if self.pinned_page_index is not None and 0 <= self.pinned_page_index < n
            else None
        )
        moved = self.pages.pop(src)
        self.pages.insert(dst, moved)
        self.current_index = self.pages.index(cur_page)
        self.pinned_page_index = self.pages.index(pin_page) if pin_page is not None else None
        self._touch()
        return [self._page_event()]

    def pin_page(self, index: int | None) -> list[dict[str, Any]]:
        """Pin a reference page on the left board in Dual-Board mode (None or same index unpins)."""
        if index is None:
            self.pinned_page_index = None
        else:
            idx = max(0, min(len(self.pages) - 1, int(index)))
            self.pinned_page_index = None if self.pinned_page_index == idx else idx
        self._touch()
        return [self._page_event()]

    def set_page_bookmark(self, index: int | None, label: str | None) -> list[dict[str, Any]]:
        idx = self.current_index if index is None else max(0, min(len(self.pages) - 1, int(index)))
        clean = str(label or "").strip()[:80]
        self.pages[idx].bookmark = clean or None
        self._touch()
        return [self._page_event()]

    def set_page_aspect(
        self,
        index: int | None = None,
        *,
        orientation: str | None = None,
        aspect: float | None = None,
    ) -> list[dict[str, Any]]:
        idx = self.current_index if index is None else max(0, min(len(self.pages) - 1, int(index)))
        target = self.pages[idx]
        if orientation == "auto":
            target.aspect = None
        elif orientation in ("portrait", "landscape"):
            dw = max(1, int(self.device.get("width", 1860)))
            dh = max(1, int(self.device.get("height", 2480)))
            short_side, long_side = min(dw, dh), max(dw, dh)
            base_portrait = round(short_side / long_side, 4) if long_side > 0 else 0.78
            base_landscape = round(long_side / short_side, 4) if short_side > 0 else 1.4
            target.aspect = base_portrait if orientation == "portrait" else base_landscape
        elif isinstance(aspect, (int, float)) and 0.35 <= float(aspect) <= 3.0:
            target.aspect = round(float(aspect), 4)
        else:
            return []
        self._touch()
        return [self._page_event()]

    def add_layer(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        kind = spec.get("kind")
        if kind not in ("image", "latex"):
            return []
        lid = self._next_layer_id
        self._next_layer_id += 1
        layer: dict[str, Any] = {
            "id": lid,
            "kind": kind,
            "x": round(max(0.0, min(0.95, float(spec.get("x", 0.15)))), 4),
            "y": round(max(0.0, min(0.95, float(spec.get("y", 0.15)))), 4),
            "w": round(max(0.05, min(0.95, float(spec.get("w", 0.40)))), 4),
            "h": round(max(0.04, min(0.95, float(spec.get("h", 0.25)))), 4),
        }
        if spec.get("src"):
            layer["src"] = str(spec["src"])
        if kind == "latex":
            layer["tex"] = str(spec.get("tex") or "")[:600]
            layer["color"] = max(0, min(4, int(spec.get("color", self.color))))
        self._stamp_page_aspect()
        self.page.layers.append(layer)
        self._touch()
        return [self._page_event()]

    def update_layer(self, layer_id: int, patch: dict[str, Any]) -> list[dict[str, Any]]:
        for ly in self.page.layers:
            if int(ly.get("id", -1)) == layer_id:
                if "x" in patch:
                    ly["x"] = round(max(-0.2, min(0.98, float(patch["x"]))), 4)
                if "y" in patch:
                    ly["y"] = round(max(-0.2, min(0.98, float(patch["y"]))), 4)
                if "w" in patch:
                    ly["w"] = round(max(0.05, min(1.0, float(patch["w"]))), 4)
                if "h" in patch:
                    ly["h"] = round(max(0.04, min(1.0, float(patch["h"]))), 4)
                if "tex" in patch and ly.get("kind") == "latex":
                    ly["tex"] = str(patch["tex"])[:600]
                if "src" in patch:
                    ly["src"] = str(patch["src"])
                if "color" in patch:
                    ly["color"] = max(0, min(4, int(patch["color"])))
                self._touch()
                return [self._page_event()]
        return []

    def delete_layer(self, layer_id: int) -> list[dict[str, Any]]:
        before = len(self.page.layers)
        self.page.layers = [ly for ly in self.page.layers if int(ly.get("id", -1)) != layer_id]
        if len(self.page.layers) == before:
            return []
        if not self.page.strokes and not self.page.backdrop and not self.page.layers:
            self.page.aspect = None
        self._touch()
        return [self._page_event()]

    def set_page_backdrop(self, asset_url: str | None) -> list[dict[str, Any]]:
        self.page.backdrop = asset_url
        if asset_url is not None:
            self._stamp_page_aspect()
        elif not self.page.strokes and not self.page.layers:
            self.page.aspect = None
        self._touch()
        return [self._page_event()]

    def import_slide_pages(self, asset_urls: list[str]) -> list[dict[str, Any]]:
        """Attach imported PDF slide pages into the deck starting at current page."""
        if not asset_urls:
            return []
        if self.active_stroke is not None:
            self._finish_stroke()
        if self.active_erasing:
            self._finish_erase()
        # If current page is completely blank, reuse it for slide 1
        start_idx = self.current_index
        slide_aspect = self.current_device_aspect()
        if not self.page.strokes and self.page.backdrop is None and not self.page.layers:
            self.page.backdrop = asset_urls[0]
            if self.page.aspect is None:
                self.page.aspect = slide_aspect
            insert_pos = start_idx + 1
            rest = asset_urls[1:]
        else:
            insert_pos = start_idx + 1
            rest = asset_urls
            self.current_index = insert_pos
        if rest and self.pinned_page_index is not None and self.pinned_page_index >= insert_pos:
            self.pinned_page_index += len(rest)
        for url in rest:
            self.pages.insert(insert_pos, self._make_page(backdrop=url, aspect=slide_aspect))
            insert_pos += 1
        self._touch()
        return [self._page_event(slide_dir=1)]
