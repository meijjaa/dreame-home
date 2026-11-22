"""Render a decoded map as SVG (embedded PNG floor plan + vector overlays). No dependencies."""

from __future__ import annotations

import base64
import struct
import zlib
from html import escape

from .maps import (
    PIXEL_CARPET,
    PIXEL_OUTSIDE,
    PIXEL_ROOM_BASE,
    PIXEL_TYPE_MASK,
    PIXEL_WALL,
    MapGrid,
)

# Colours of the "Dreame Light" scheme, as used by the Dreamehome app (via Tasshack/dreame-vacuum).
ROOM_COLORS = [(171, 199, 248), (249, 224, 125), (184, 227, 255), (184, 217, 141)]
FLOOR_COLOR = (221, 221, 221)
WALL_COLOR = (150, 166, 192)
MATERIAL_SHADE = 0.96  # plank / tile lines
CARPET_SHADE = 0.84  # carpet raster

PATH_COLOR = "#ffffff"
PATH_SHADOW = "#5f6b7a"
CHARGER_COLOR = "#3cc46b"
ZONE_STYLES = {
    "no_go": ("#b10000", "#c70000"),
    "no_mop": ("#aa2fff", "#9900d2"),
    "carpet": ("url(#carpet)", "#8a7a66"),
}
WALL_LINE_COLOR = "#c70000"
OBSTACLE_COLORS = {
    "liquid_stain": "#3d8fe0", "stain": "#3d8fe0", "dried_stain": "#3d8fe0", "uncleanable_stain": "#3d8fe0",
    "pet_waste": "#9a6a36", "pet": "#9a6a36", "food_bowl": "#9a6a36", "pet_bed": "#9a6a36",
    "wire": "#ef9a2a", "thread": "#ef9a2a", "power_strip": "#ef9a2a",
}
OBSTACLE_DEFAULT_COLOR = "#6b7684"

SCALE = 4  # display pixels per map pixel
MARGIN = 4  # map pixels around the cropped area


def _png(width: int, height: int, rows: list[bytes], palette: list[tuple[int, int, int]], transparent: int) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + row for row in rows)
    trns = bytes(0 if i == transparent else 255 for i in range(len(palette)))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0))
        + chunk(b"PLTE", b"".join(bytes(c) for c in palette))
        + chunk(b"tRNS", trns)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def _rotate(grid: MapGrid) -> tuple[int, int, bytearray, callable]:
    """Rotate pixels counter-clockwise by grid.rotation; return a point transform as well."""
    w, h, src = grid.width, grid.height, grid.pixels
    rot = grid.rotation
    if rot not in (90, 180, 270):
        return w, h, src, lambda x, y: (x, y)
    if rot == 180:
        return w, h, src[::-1], lambda x, y: (w - x, h - y)
    out = bytearray(w * h)
    if rot == 90:  # (x, y) -> (y, w - 1 - x)
        for y in range(h):
            for x in range(w):
                out[(w - 1 - x) * h + y] = src[y * w + x]
        return h, w, out, lambda x, y: (y, w - x)
    for y in range(h):  # 270: (x, y) -> (h - 1 - y, x)
        for x in range(w):
            out[x * h + (h - 1 - y)] = src[y * w + x]
    return h, w, out, lambda x, y: (h - y, x)


def _shade(color: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return tuple(int(c * factor) for c in color)


def render_placeholder(text: str) -> bytes:
    """Empty map with a short message (used instead of showing stale data)."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 200" width="320" height="200">'
        '<rect x="1" y="1" width="318" height="198" rx="10" fill="#eef1f5" stroke="#c9d0d9" stroke-dasharray="6 4"/>'
        '<text x="160" y="104" font-size="15" font-family="sans-serif" text-anchor="middle" '
        f'dominant-baseline="middle" fill="#5a6270">{escape(text)}</text></svg>'
    ).encode()


def _neighbors(width: int, height: int, pixels: bytearray, grid: MapGrid) -> dict[int, set[int]]:
    """Room adjacency: from the map data (nei_id) plus rooms that touch across a thin wall."""
    adj: dict[int, set[int]] = {}

    def link(a: int, b: int) -> None:
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)

    for room, info in grid.room_info.items():
        for other in info.neighbors:
            if other != room:
                link(room, other)
    step = 3  # walls are 1-2 pixels thick
    for y in range(height - step):
        base = y * width
        for x in range(width - step):
            a = pixels[base + x] & PIXEL_TYPE_MASK
            if a < PIXEL_ROOM_BASE:
                continue
            for b in (pixels[base + x + step], pixels[base + step * width + x]):
                b &= PIXEL_TYPE_MASK
                if b >= PIXEL_ROOM_BASE and b != a:
                    link(a - PIXEL_ROOM_BASE, b - PIXEL_ROOM_BASE)
    return adj


def _room_colors(room_ids: list[int], adj: dict[int, set[int]]) -> dict[int, int]:
    """One of the 4 app colours per room so neighbours differ (same greedy order as the app)."""
    order = sorted(room_ids, key=lambda r: (-len(adj.get(r, ())), r))
    color_of: dict[int, int] = {}
    usage = [0] * len(ROOM_COLORS)
    for room in order:
        taken = {color_of[n] for n in adj.get(room, ()) if n in color_of}
        candidates = sorted(range(len(ROOM_COLORS)), key=lambda c: (usage[c], c))
        color = next((c for c in candidates if c not in taken), candidates[0])
        color_of[room] = color
        usage[color] += 1
    return color_of


def _joint(material: int, direction: int, x: int, y: int) -> bool:
    """True where a plank or tile joint is drawn."""
    if material == 1:  # wood: planks 4 px wide, staggered joints every 16 px
        along, across = (x, y) if direction == 0 else (y, x)
        return across % 4 == 0 or (along + (across // 4) * 7) % 16 == 0
    if material == 2:  # tiles of 10 px
        return x % 10 == 0 or y % 10 == 0
    return False


def render_svg(grid: MapGrid, rooms: dict[int, str] | None = None, active_rooms: list[int] | None = None) -> bytes:
    rooms = rooms or {}
    width, height, pixels, tf = _rotate(grid)
    swapped = grid.rotation in (90, 270)

    # Crop to the used area.
    xs, ys = [], []
    for y in range(height):
        row = pixels[y * width : (y + 1) * width]
        if any(row):
            ys.append(y)
            first = next(i for i, p in enumerate(row) if p)
            last = width - 1 - next(i for i, p in enumerate(reversed(row)) if p)
            xs += [first, last]
    if not xs:
        return render_placeholder("Lege kaart")
    x0, x1 = max(min(xs) - MARGIN, 0), min(max(xs) + MARGIN, width - 1)
    y0, y1 = max(min(ys) - MARGIN, 0), min(max(ys) + MARGIN, height - 1)
    cw, ch = x1 - x0 + 1, y1 - y0 + 1

    types = sorted({p & PIXEL_TYPE_MASK for p in pixels} - {PIXEL_OUTSIDE})
    room_ids = [v - PIXEL_ROOM_BASE for v in types if v >= PIXEL_ROOM_BASE]
    color_index = _room_colors(room_ids, _neighbors(width, height, pixels, grid))

    # Palette: 0 transparent; per pixel type a plain, a joint-line and a carpet entry.
    palette = [(255, 255, 255)]
    entry: dict[int, tuple[int, int, int]] = {}
    for value in types:
        if value == PIXEL_WALL:
            color = WALL_COLOR
        elif value >= PIXEL_ROOM_BASE:
            color = ROOM_COLORS[color_index[value - PIXEL_ROOM_BASE]]
        else:
            color = FLOOR_COLOR
        entry[value] = (len(palette), len(palette) + 1, len(palette) + 2)
        palette += [color, _shade(color, MATERIAL_SHADE), _shade(color, CARPET_SHADE)]

    material: dict[int, tuple[int, int]] = {}
    for room, info in grid.room_info.items():
        direction = (90 - info.direction) if swapped and info.direction in (0, 90) else info.direction
        material[PIXEL_ROOM_BASE + room] = (info.material, direction)

    sums: dict[int, list[float]] = {}
    rows = []
    for y in range(y0, y1 + 1):
        row = pixels[y * width + x0 : y * width + x1 + 1]
        out = bytearray(len(row))
        for i, p in enumerate(row):
            if not p:
                continue
            value = p & PIXEL_TYPE_MASK
            plain, line, carpet = entry[value]
            x = x0 + i
            if p & PIXEL_CARPET:
                out[i] = carpet if (x % 2 == 0 or y % 2 == 0) else plain
            elif value in material and _joint(*material[value], x, y):
                out[i] = line
            else:
                out[i] = plain
            if value >= PIXEL_ROOM_BASE:
                s = sums.setdefault(value - PIXEL_ROOM_BASE, [0.0, 0.0, 0])
                s[0] += i
                s[1] += y - y0
                s[2] += 1
        rows.append(bytes(out))
    png = base64.b64encode(_png(cw, ch, rows, palette, 0)).decode()

    def pt(x: float, y: float) -> tuple[float, float]:
        rx, ry = tf(x, y)
        return round(rx - x0, 2), round(ry - y0, 2)

    def points(line) -> str:
        return " ".join(f"{px},{py}" for px, py in (pt(x, y) for x, y in line))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {cw} {ch}" width="{cw * SCALE}" height="{ch * SCALE}">',
        '<defs><pattern id="carpet" width="2" height="2" patternUnits="userSpaceOnUse">'
        '<rect width="2" height="2" fill="#000" fill-opacity="0.08"/>'
        '<path d="M0 0H2M0 0V2" stroke="#000" stroke-opacity="0.25" stroke-width="0.5"/></pattern></defs>',
        f'<image href="data:image/png;base64,{png}" width="{cw}" height="{ch}" style="image-rendering:pixelated"/>',
    ]

    for zone in grid.zones:
        fill, stroke = ZONE_STYLES.get(zone.kind, ZONE_STYLES["no_go"])
        opacity = "1" if zone.kind == "carpet" else "0.2"
        parts.append(
            f'<polygon points="{points(zone.points)}" fill="{fill}" fill-opacity="{opacity}" '
            f'stroke="{stroke}" stroke-opacity="0.8" stroke-width="0.5"/>'
        )
    for wall in grid.walls:
        parts.append(
            f'<polyline points="{points(wall)}" fill="none" stroke="{WALL_LINE_COLOR}" stroke-opacity="0.8" '
            'stroke-width="0.8" stroke-linecap="round"/>'
        )

    for line in grid.path:
        pts = points(line)
        parts.append(
            f'<polyline points="{pts}" fill="none" stroke="{PATH_SHADOW}" stroke-width="1" '
            'stroke-linejoin="round" stroke-linecap="round" opacity="0.2"/>'
            f'<polyline points="{pts}" fill="none" stroke="{PATH_COLOR}" stroke-width="0.55" '
            'stroke-linejoin="round" stroke-linecap="round"/>'
        )

    for obstacle in grid.obstacles:
        ox, oy = pt(obstacle.x, obstacle.y)
        color = OBSTACLE_COLORS.get(obstacle.type, OBSTACLE_DEFAULT_COLOR)
        parts.append(
            f'<circle cx="{ox}" cy="{oy}" r="1.3" fill="{color}" stroke="#fff" stroke-width="0.4">'
            f'<title>{escape(obstacle.type)} ({obstacle.confidence}%)</title></circle>'
        )

    font = max(3.0, min(cw, ch) / 26)
    for room, (sx, sy, n) in sums.items():
        if n < 30:
            continue
        name = escape(rooms.get(room, f"Kamer {room}"))
        weight = "700" if active_rooms and room in active_rooms else "500"
        parts.append(
            f'<text x="{sx / n:.1f}" y="{sy / n:.1f}" font-size="{font:.1f}" font-family="sans-serif" '
            f'font-weight="{weight}" text-anchor="middle" dominant-baseline="middle" fill="#ffffff" '
            f'stroke="#000" stroke-opacity="0.3" stroke-width="{font / 7:.2f}" paint-order="stroke">{name}</text>'
        )

    if grid.charger:
        cx, cy = pt(*grid.charger)
        parts.append(
            f'<g transform="translate({cx},{cy})"><circle r="3" fill="{CHARGER_COLOR}" stroke="#fff" stroke-width="0.6"/>'
            '<path d="M0.4 -2 L-1.2 0.3 H0 L-0.4 2 L1.2 -0.3 H0 Z" fill="#fff"/></g>'
        )
    if grid.robot:
        rx, ry = pt(grid.robot[0], grid.robot[1])
        # Map angle is counter-clockwise in map coordinates; SVG y points down.
        angle = -(grid.robot[2]) - (grid.rotation if grid.rotation in (90, 180, 270) else 0)
        parts.append(
            f'<g transform="translate({rx},{ry}) rotate({angle:.0f})">'
            '<circle r="3.4" fill="#fff" stroke="#8d99aa" stroke-width="0.5"/>'
            '<circle r="1.3" fill="none" stroke="#8d99aa" stroke-width="0.45"/>'
            '<path d="M2 -0.9 L3 0 L2 0.9 Z" fill="#4a5566"/></g>'
        )
    parts.append("</svg>")
    return "".join(parts).encode()
