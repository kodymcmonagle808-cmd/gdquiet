"""The drag-a-box screen region picker (a fullscreen Tk overlay).

This is the only part of GD Quiet that uses Tk. It's kept in its own module and
imported only when you click Drag Box on Screen, so the rest of the app (and
its tests) never load tkinter.
"""

from __future__ import annotations

import tkinter as tk
from typing import Any

import mss
from PIL import Image, ImageEnhance, ImageTk

from screen_reader import get_virtual_screen_bounds


class RegionSelectorOverlay:
    """Fullscreen screenshot overlay letting the user drag a box over the % text."""

    def __init__(self, parent: tk.Tk, on_selected: Any, on_cancel: Any) -> None:
        self.parent = parent
        self.on_selected = on_selected
        self.on_cancel = on_cancel
        self.vx, self.vy, self.vw, self.vh = get_virtual_screen_bounds()

        with mss.MSS() as sct:
            shot = sct.grab({"left": self.vx, "top": self.vy, "width": self.vw, "height": self.vh})
            raw_img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

        dimmed = ImageEnhance.Brightness(raw_img).enhance(0.55)
        self._photo = ImageTk.PhotoImage(dimmed)
        self._start: tuple[int, int] | None = None
        self._rect_id: int | None = None
        self._size_id: int | None = None

        self.win = tk.Toplevel(parent)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.geometry(f"{self.vw}x{self.vh}+{self.vx}+{self.vy}")
        self.win.configure(cursor="crosshair")

        self.canvas = tk.Canvas(self.win, width=self.vw, height=self.vh, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_image(0, 0, image=self._photo, anchor="nw")
        self.canvas.create_rectangle(
            self.vw // 2 - 350, 14, self.vw // 2 + 350, 52,
            fill="#0b0f17", outline="#38bdf8", width=1,
        )
        self.canvas.create_text(
            self.vw // 2,
            33,
            text="Drag a box tightly around the % number  •  Release to save  •  Esc to cancel",
            fill="#f8fafc",
            font=("Segoe UI", 11, "bold"),
        )

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.win.bind("<Escape>", self._cancel)
        self.win.focus_force()

    def _on_press(self, event: tk.Event) -> None:
        self._start = (int(event.x), int(event.y))
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
        if self._size_id is not None:
            self.canvas.delete(self._size_id)
        self._rect_id = self.canvas.create_rectangle(
            event.x,
            event.y,
            event.x,
            event.y,
            outline="#38bdf8",
            width=2,
        )
        self._size_id = self.canvas.create_text(
            event.x + 8,
            max(64, event.y - 12),
            text="0×0 px",
            fill="#38bdf8",
            anchor="w",
            font=("Consolas", 10, "bold"),
        )

    def _on_drag(self, event: tk.Event) -> None:
        if not self._start or self._rect_id is None:
            return
        x0, y0 = self._start
        x1, y1 = int(event.x), int(event.y)
        self.canvas.coords(self._rect_id, x0, y0, x1, y1)
        if self._size_id is not None:
            self.canvas.coords(self._size_id, min(x0, x1), max(64, min(y0, y1) - 12))
            self.canvas.itemconfigure(self._size_id, text=f"{abs(x1 - x0)}×{abs(y1 - y0)} px")

    def _on_release(self, event: tk.Event) -> None:
        if not self._start:
            self._cancel()
            return
        x1, y1 = self._start
        x2, y2 = int(event.x), int(event.y)
        left = self.vx + min(x1, x2)
        top = self.vy + min(y1, y2)
        width = abs(x2 - x1)
        height = abs(y2 - y1)
        self.win.destroy()
        if width < 12 or height < 10:
            self.on_cancel()
            return
        self.on_selected(left, top, width, height)

    def _cancel(self, _event: Any = None) -> None:
        try:
            self.win.destroy()
        except Exception:
            pass
        self.on_cancel()
