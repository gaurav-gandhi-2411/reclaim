from __future__ import annotations

# ADR-0052: PLACEHOLDER tray icons, generated at runtime (no image files, no Pillow). Plain
# shapes in three colour states plus grey for "unknown"; no logo or brand art. The shape differs
# per state as well as the colour, so the state is not carried by colour alone. Final icons come
# with the rename (roadmap 1b). Colours are placeholders, not design tokens: the tray has no
# tokens source yet.
from collections.abc import Callable

from reclaim.tray_state import IconState

ICON_SIZE = 16

# (blue, green, red) channel order, because the pixel buffer is BGRA.
_COLOURS_BGR: dict[IconState, tuple[int, int, int]] = {
    "ok": (0x5B, 0x9E, 0x2E),
    "warn": (0x00, 0xA1, 0xE0),
    "critical": (0x3A, 0x3A, 0xD0),
    "unknown": (0x80, 0x80, 0x80),
}


def _inside(state: IconState, x: float, y: float, size: int) -> bool:
    """Pixel-centre test of the state's shape on a `size` x `size` grid."""
    c = (size - 1) / 2.0
    dx, dy = abs(x - c), abs(y - c)
    r = size / 2.0 - 0.5
    shapes: dict[IconState, Callable[[], bool]] = {
        "ok": lambda: dx * dx + dy * dy <= r * r,  # disc
        "warn": lambda: dx + dy <= r,  # diamond
        "critical": lambda: dx <= r * 0.85 and dy <= r * 0.85,  # square
        "unknown": lambda: r * r * 0.35 <= dx * dx + dy * dy <= r * r,  # ring
    }
    return shapes[state]()


def render_icon_bgra(state: IconState, size: int = ICON_SIZE) -> bytes:
    """`size` x `size` top-down 32-bit BGRA pixels: opaque shape, transparent elsewhere."""
    blue, green, red = _COLOURS_BGR[state]
    out = bytearray()
    for row in range(size):
        for col in range(size):
            if _inside(state, float(col), float(row), size):
                out += bytes((blue, green, red, 0xFF))
            else:
                out += bytes((0, 0, 0, 0))
    return bytes(out)
