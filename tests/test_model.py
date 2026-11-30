"""Unit tests for BoardState: precision eraser, crop margins, shape snap, dual-board pages."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import slate_server as ss  # noqa: E402


class ModelFeatureTests(unittest.TestCase):
    def test_precision_eraser_splits_stroke_and_undoes_atomically(self) -> None:
        b = ss.BoardState()
        b.update_view({"eraserMode": "precision"})

        # Draw a long horizontal stroke from x=0.10 to x=0.90 at y=0.50 (41 points)
        b.handle_pen(ss.MSG_PEN_DOWN, 0.10, 0.50, 0.7, 0, 1)
        for i in range(1, 41):
            x = 0.10 + 0.80 * (i / 40.0)
            b.handle_pen(ss.MSG_PEN_MOVE, x, 0.50, 0.7, 0, i + 1)
        b.handle_pen(ss.MSG_PEN_UP, 0.90, 0.50, 0.0, 0, 50)
        self.assertEqual(len(b.page.strokes), 1)

        # Erase right in the middle (0.50, 0.50) -> splits into 2 surviving segments!
        b.handle_pen(ss.MSG_PEN_DOWN, 0.50, 0.50, 0.5, ss.FLAG_ERASER, 60)
        b.handle_pen(ss.MSG_PEN_UP, 0.50, 0.50, 0.0, ss.FLAG_ERASER, 70)
        self.assertEqual(len(b.page.strokes), 2)

        # Undo restores original single stroke; redo restores the split!
        b.undo()
        self.assertEqual(len(b.page.strokes), 1)
        b.redo()
        self.assertEqual(len(b.page.strokes), 2)

    def test_safe_margin_crop_ignores_kindle_toolbar_taps(self) -> None:
        b = ss.BoardState()
        b.update_view({"crop": {"top": 0.08}})

        # Tap in top toolbar strip (y=0.03) from Kindle device -> ignored
        b.handle_pen(ss.MSG_PEN_DOWN, 0.50, 0.03, 0.8, 0, 10, count_device_event=True)
        b.handle_pen(ss.MSG_PEN_MOVE, 0.52, 0.04, 0.8, 0, 20, count_device_event=True)
        b.handle_pen(ss.MSG_PEN_UP, 0.52, 0.04, 0.0, 0, 30, count_device_event=True)
        self.assertEqual(len(b.page.strokes), 0)

        # Write in main writing area (y=0.30) -> recorded normally
        b.handle_pen(ss.MSG_PEN_DOWN, 0.30, 0.30, 0.8, 0, 40, count_device_event=True)
        b.handle_pen(ss.MSG_PEN_MOVE, 0.40, 0.35, 0.8, 0, 50, count_device_event=True)
        b.handle_pen(ss.MSG_PEN_UP, 0.40, 0.35, 0.0, 0, 60, count_device_event=True)
        self.assertEqual(len(b.page.strokes), 1)

    def test_shape_snap_and_page_operations(self) -> None:
        b = ss.BoardState()
        b.handle_pen(ss.MSG_PEN_DOWN, 0.1, 0.1, 0.7, 0, 1)
        b.handle_pen(ss.MSG_PEN_MOVE, 0.9, 0.12, 0.7, 0, 2)
        b.handle_pen(ss.MSG_PEN_UP, 0.9, 0.12, 0.0, 0, 3)
        sid = b.page.strokes[0]["id"]

        b.snap_stroke(sid, [[0.1, 0.1, 0.7], [0.9, 0.1, 0.7]])
        self.assertTrue(b.page.strokes[0].get("snapped"))
        self.assertEqual(b.page.strokes[0]["points"][-1][1], 0.1)

        # Dual-board prev_page tracks previous page cleanly
        self.assertIsNone(b.prev_page)
        b.duplicate_page()
        self.assertEqual(len(b.pages), 2)
        self.assertEqual(b.current_index, 1)
        self.assertIsNotNone(b.prev_page)
        self.assertEqual(len(b.page.strokes), 1)

        b.delete_page(1)
        self.assertEqual(len(b.pages), 1)
        self.assertEqual(b.current_index, 0)

    def test_side_button_while_writing_highlights(self) -> None:
        b = ss.BoardState()
        # Default tool is pen (color 0); holding side button while writing creates gold highlighter
        b.handle_pen(ss.MSG_PEN_DOWN, 0.2, 0.5, 0.6, ss.FLAG_BUTTON, 10)
        b.handle_pen(ss.MSG_PEN_MOVE, 0.6, 0.5, 0.6, ss.FLAG_BUTTON, 20)
        b.handle_pen(ss.MSG_PEN_UP, 0.6, 0.5, 0.0, ss.FLAG_BUTTON, 30)
        self.assertEqual(len(b.page.strokes), 1)
        self.assertEqual(b.page.strokes[0]["tool"], "highlighter")
        self.assertEqual(b.page.strokes[0]["color"], 2)

    def test_pinned_reference_board_bookmarks_layers_and_laser_tool(self) -> None:
        b = ss.BoardState()
        b.set_page_bookmark(0, "Theorem 1.1")
        b.page_new()
        b.page_new()
        b.page_new()
        self.assertEqual(len(b.pages), 4)
        self.assertEqual(b.current_index, 3)
        self.assertEqual(b.left_page_index, 2)

        # Pin page 0 -> left board stays locked to page 0 even while on page 3!
        b.pin_page(0)
        self.assertEqual(b.pinned_page_index, 0)
        self.assertEqual(b.left_page_index, 0)
        assert b.prev_page is not None
        self.assertEqual(b.prev_page.bookmark, "Theorem 1.1")

        # Moving back to page 0 falls back cleanly (never duplicates page 0 on both panes)
        b.switch_page(0)
        self.assertIsNone(b.left_page_index)
        b.switch_page(2)
        self.assertEqual(b.left_page_index, 0)

        # Unpin by toggling same index
        b.pin_page(0)
        self.assertIsNone(b.pinned_page_index)
        self.assertEqual(b.left_page_index, 1)

        # Layers: add, update, delete
        b.add_layer({"kind": "latex", "tex": r"\int_0^1 x\,dx", "src": "/api/assets/eq.png", "x": 0.2, "y": 0.2, "w": 0.3, "h": 0.1})
        self.assertEqual(len(b.page.layers), 1)
        lid = b.page.layers[0]["id"]
        b.update_layer(lid, {"x": 0.45, "y": 0.55})
        self.assertAlmostEqual(b.page.layers[0]["x"], 0.45, places=3)
        b.delete_layer(lid)
        self.assertEqual(len(b.page.layers), 0)

        # Dedicated Laser Tool: Down/Move emit laser hover events without creating strokes!
        b.set_tool("laser")
        evs = b.handle_pen(ss.MSG_PEN_DOWN, 0.4, 0.5, 0.8, 0, 100)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["type"], "hover")
        self.assertTrue(evs[0]["laser"])
        evs2 = b.handle_pen(ss.MSG_PEN_MOVE, 0.6, 0.5, 0.8, 0, 110)
        self.assertTrue(evs2[0]["laser"])
        b.handle_pen(ss.MSG_PEN_UP, 0.6, 0.5, 0.0, 0, 120)
        self.assertEqual(len(b.page.strokes), 0)

    def test_reorder_undo_delete_and_edit_strokes(self) -> None:
        b = ss.BoardState()
        b.set_page_bookmark(0, "Alpha")
        b.page_new()
        b.set_page_bookmark(1, "Beta")
        b.page_new()
        b.set_page_bookmark(2, "Gamma")
        b.pin_page(0)  # pin "Alpha"
        b.switch_page(1)  # active = "Beta"

        # Move "Alpha" from index 0 -> index 2: order becomes [Beta, Gamma, Alpha]
        b.reorder_page(0, 2)
        self.assertEqual([p.bookmark for p in b.pages], ["Beta", "Gamma", "Alpha"])
        self.assertEqual(b.current_index, 0)  # still on "Beta"
        self.assertEqual(b.pinned_page_index, 2)  # still pinned to "Alpha"

        # Delete "Gamma" (index 1), then undo delete -> restores "Gamma" at index 1
        b.delete_page(1)
        self.assertEqual([p.bookmark for p in b.pages], ["Beta", "Alpha"])
        b.undo_delete_page()
        self.assertEqual([p.bookmark for p in b.pages], ["Beta", "Gamma", "Alpha"])
        self.assertEqual(b.current_index, 1)

        # Batch edit strokes: recolor, duplicate, delete + undo
        b.handle_pen(ss.MSG_PEN_DOWN, 0.2, 0.2, 0.7, 0, 1)
        b.handle_pen(ss.MSG_PEN_UP, 0.3, 0.3, 0.0, 0, 2)
        self.assertEqual(len(b.page.strokes), 1)
        self.assertEqual(b.page.strokes[0]["color"], 0)

        b.edit_strokes(2, 3, [0])  # recolor to coral (3)
        self.assertEqual(b.page.strokes[0]["color"], 3)

        b.edit_strokes(3, 0, [0])  # duplicate shifted by (+0.035, +0.035)
        self.assertEqual(len(b.page.strokes), 2)
        self.assertAlmostEqual(b.page.strokes[1]["points"][0][0], 0.235, places=3)

        b.edit_strokes(1, 0, [0])  # delete original
        self.assertEqual(len(b.page.strokes), 1)
        b.undo()  # restores both strokes atomically
        self.assertEqual(len(b.page.strokes), 2)


if __name__ == "__main__":
    unittest.main()
