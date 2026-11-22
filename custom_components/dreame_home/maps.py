"""Decode Dreame map data (saved floor maps and the live map).

Saved floors: property 6.8 (MAP_LIST) holds {"object_name": ..., "md5": ...}. That object is a JSON file:
{"curr_id": <active map id>, "mapstr": [{"map": <encoded map>, "name": ..., "angle": ...}]}.

Live map: a full "I" frame (from action 6.1 or an object 6.3 push) followed by "P" frames pushed over
MQTT as property 6.1. A P frame only holds the pixel difference with the previous frame, the new robot
position and the new piece of path. LiveMap applies them in order (frame id must increase by one).

Encoded map: url-safe base64 [-> AES-CBC when encrypted] -> zlib -> 27 byte header + width*height
pixels + JSON trailer. Header (little endian int16): 0 map id, 2 frame id, (int8) 4 frame type,
5/7/9 robot x/y/angle, 11/13/15 charger x/y/angle, 17 grid size (mm per pixel), 19 width, 21 height,
23 left, 25 top (mm). Pixel row 0 is the *bottom* of the map. Formats follow Tasshack/dreame-vacuum (MIT).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import struct
import zlib
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_LOGGER = logging.getLogger(__name__)

HEADER_SIZE = 27
PATH_RE = re.compile(r"([MWSLl])(-?\d+),(-?\d+)")
OVERLAY_KEYS = ("vw", "ai_obstacle", "seg_inf")
V3_KEYS = ("saveMapId", "cover", "diff", "curtain")

# Classified pixel values in MapGrid.pixels (low 7 bits); bit 7 = carpet
PIXEL_OUTSIDE = 0
PIXEL_FLOOR = 1
PIXEL_WALL = 2
PIXEL_ROOM_BASE = 10  # room n -> 10 + n
PIXEL_CARPET = 0x80
PIXEL_TYPE_MASK = 0x7F

Polyline = list[tuple[float, float]]

# AI obstacle types (Tasshack ObstacleType); unknown types are shown as "obstacle".
OBSTACLE_TYPES = {
    128: "base", 129: "scale", 130: "thread", 131: "wire", 132: "toy", 133: "shoes", 134: "sock",
    135: "pet_waste", 136: "trash_can", 137: "fabric", 138: "power_strip", 139: "liquid_stain",
    142: "obstacle", 158: "pet", 163: "cleaning_tools", 169: "stain", 201: "easy_to_stuck_furniture",
    202: "uncleanable_stain", 204: "leg", 205: "large_particles", 206: "dried_stain", 209: "food_bowl",
    210: "pet_bed", 225: "hair", 226: "paper", 229: "sundry",
}
# Not drawn: cleaned/skipped stains, blocked-room markers and types Tasshack also hides.
HIDDEN_OBSTACLE_TYPES = {160, 166, 200, 207, 214, 215, 216, 217, 228}


@dataclass
class Zone:
    kind: str  # "no_go", "no_mop", "carpet"
    points: list[tuple[float, float]]


@dataclass
class Obstacle:
    x: float
    y: float
    type: str
    confidence: int


@dataclass
class RoomInfo:
    neighbors: list[int] = field(default_factory=list)
    material: int = 0  # 0 unknown, 1 wood, 2 tile
    direction: int = 0  # wood plank direction: 0 horizontal, 90 vertical


@dataclass
class MapGrid:
    """Decoded map image, classified per pixel. Row 0 is the top of the image.

    All positions are in image pixel coordinates (x right, y down)."""

    width: int
    height: int
    pixels: bytearray
    rotation: int = 0
    charger: tuple[float, float] | None = None
    robot: tuple[float, float, float] | None = None  # x, y, angle (degrees)
    path: list[Polyline] = field(default_factory=list)
    zones: list[Zone] = field(default_factory=list)
    walls: list[Polyline] = field(default_factory=list)  # virtual walls
    obstacles: list[Obstacle] = field(default_factory=list)
    room_info: dict[int, RoomInfo] = field(default_factory=dict)


@dataclass
class MapFrame:
    map_id: int
    rooms: dict[int, str]
    grid: MapGrid | None
    active_rooms: list[int] = field(default_factory=list)
    frame_type: str = "I"  # "I" = full map, "P" = partial update (diff against previous frame)
    frame_id: int = 0

    @property
    def full(self) -> bool:
        return self.frame_type != "P"


@dataclass
class Floor:
    """A saved map (floor)."""

    map_id: int
    name: str
    rooms: dict[int, str] = field(default_factory=dict)
    grid: MapGrid | None = None


@dataclass
class MapList:
    current_id: int | None
    floors: dict[int, Floor]


class MapDecodeError(Exception):
    """Map data could not be decoded."""


@dataclass
class RawMap:
    """A decoded but unclassified map frame, in device coordinates (mm, y up)."""

    map_id: int
    frame_id: int
    frame_type: str
    robot: tuple[int, int, int] | None
    charger: tuple[int, int] | None
    grid_size: int
    width: int
    height: int
    left: int
    top: int
    pixels: bytearray  # raw device values, row 0 = bottom
    trailer: dict[str, Any]

    @property
    def v3(self) -> bool:
        return any(k in self.trailer for k in V3_KEYS)

    def path_string(self) -> str | None:
        cover = self.trailer.get("cover")
        if isinstance(cover, dict) and cover.get("tr"):
            return cover["tr"]
        return self.trailer.get("tr")


def parse_map_list_property(value: Any) -> tuple[str | None, str | None]:
    """Return (object_name, md5) from the MAP_LIST property value."""
    if not value:
        return None, None
    try:
        data = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return str(value), None
    if not isinstance(data, dict):
        return None, None
    return data.get("object_name") or data.get("obj_name"), data.get("md5")


def _classify(raw: bytes, trailer: dict[str, Any], v3: bool, frame_map: bool) -> bytearray:
    """Map device pixel values to PIXEL_* codes."""
    ris = trailer.get("ris", -1)
    out = bytearray(len(raw))
    for i, p in enumerate(raw):
        if p == 0:
            continue
        value = PIXEL_OUTSIDE
        if v3:
            carpet = p & 0x80
            seg, wall = p & 0x1F, (p >> 5) & 0x03
            if seg == 31:
                value = PIXEL_WALL if wall else PIXEL_FLOOR
            elif seg:
                value = PIXEL_WALL if wall in (1, 2) else PIXEL_ROOM_BASE + seg
        elif frame_map:
            carpet = p & 0x03 == 3
            seg = p >> 2
            if seg == 63:
                value = PIXEL_WALL
            elif seg in (61, 62):
                value = PIXEL_FLOOR
            elif 0 < seg < 61:
                value = PIXEL_ROOM_BASE + seg
            elif p & 0x3F == 2:
                value = PIXEL_WALL
            elif p & 0x3F in (1, 3):
                value = PIXEL_FLOOR
        elif ris in (0, 1, 2):
            carpet = p & 0x03 == 3
            seg = p & 0x3F
            if seg == 2:
                value = PIXEL_WALL
            elif seg:
                value = PIXEL_FLOOR
        else:
            carpet = p & 0x40
            seg = p & 0x3F
            if p >> 7:
                value = PIXEL_WALL
            elif seg:
                value = PIXEL_ROOM_BASE + seg
        if carpet and value not in (PIXEL_OUTSIDE, PIXEL_WALL):
            value |= PIXEL_CARPET
        out[i] = value
    return out


def _rect_points(area: list) -> list[tuple[float, float]] | None:
    if not isinstance(area, list) or len(area) < 4:
        return None
    x0, y0, x1, y1 = (float(v) for v in area[:4])
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _overlays(trailer: dict[str, Any], to_px) -> tuple[list[Zone], list[Polyline], list[Obstacle]]:
    """Restricted zones, manual carpets, virtual walls and AI obstacles from the trailer."""
    zones: list[Zone] = []
    walls: list[Polyline] = []
    obstacles: list[Obstacle] = []

    vw = trailer.get("vw")
    if isinstance(vw, dict):
        for key, kind in (("rect", "no_go"), ("mop", "no_mop"), ("addcpt", "carpet")):
            for area in vw.get(key) or []:
                points = _rect_points(area)
                if points:
                    zones.append(Zone(kind, [to_px(x, y) for x, y in points]))
        for line in vw.get("line") or []:
            if isinstance(line, list) and len(line) >= 4:
                walls.append([to_px(float(line[0]), float(line[1])), to_px(float(line[2]), float(line[3]))])

    for item in trailer.get("ai_obstacle") or []:
        if not isinstance(item, list) or len(item) < 4:
            continue
        try:
            kind = int(item[2])
            confidence = int(float(item[3]) * 100)
            x, y = float(item[0]), float(item[1])
        except (TypeError, ValueError):
            continue
        ignore = int(item[18]) if len(item) > 18 and str(item[18]).isdigit() else 0
        if kind in HIDDEN_OBSTACLE_TYPES or ignore in (1, 4) or 0 < confidence < 50:
            continue
        obstacles.append(Obstacle(*to_px(x, y), OBSTACLE_TYPES.get(kind, "obstacle"), confidence))

    return zones, walls, obstacles


def parse_path(path: str) -> tuple[list[Polyline], bool]:
    """Parse a "tr" path string into polylines in mm.

    M/W/S start a new line at an absolute point, L draws relative to the previous point,
    l draws to an absolute point. Returns (lines, continues): continues is True when the
    first line connects to the path of the previous frame (starts with "l")."""
    lines: list[Polyline] = []
    continues = False
    x = y = 0
    for op, dx, dy in PATH_RE.findall(path):
        dx, dy = int(dx), int(dy)
        if op == "L":
            x, y = x + dx, y + dy
            if not lines:
                lines.append([])
            lines[-1].append((x, y))
        elif op == "l":
            x, y = dx, dy
            if not lines:
                continues = True
                lines.append([])
            lines[-1].append((x, y))
        else:
            x, y = dx, dy
            lines.append([(x, y)])
    return lines, continues


def decode_raw(raw: str, iv: str | None = None, key: str | None = None) -> RawMap:
    """Decode an encoded map string into a RawMap."""
    raw = raw.strip().replace("_", "/").replace("-", "+")
    if "," in raw and key is None:
        raw, key = raw.split(",", 1)
    data = base64.decodebytes(raw.encode())
    if key:
        if not iv:
            raise MapDecodeError("Map is encrypted and no key is known for this model")
        aes_key = hashlib.sha256(key.encode()).hexdigest()[:32].encode()
        decryptor = Cipher(algorithms.AES(aes_key), modes.CBC(iv.encode())).decryptor()
        data = decryptor.update(data) + decryptor.finalize()
    try:
        data = zlib.decompress(data)
    except zlib.error as err:
        raise MapDecodeError(f"Map decompression failed: {err}") from err
    if len(data) < HEADER_SIZE:
        raise MapDecodeError("Map too short")

    map_id, frame_id = struct.unpack_from("<hh", data, 0)
    frame_type = chr(data[4]) if 32 < data[4] < 127 else str(data[4])
    robot_x, robot_y, robot_a = struct.unpack_from("<hhh", data, 5)
    charger_x, charger_y = struct.unpack_from("<hh", data, 11)
    grid_size, width, height, left, top = struct.unpack_from("<hhhhh", data, 17)
    width, height = max(width, 0), max(height, 0)
    image_end = HEADER_SIZE + width * height
    try:
        trailer = json.loads(data[image_end:].decode("utf-8")) if len(data) > image_end else {}
    except ValueError:
        trailer = {}
    if not isinstance(trailer, dict):
        trailer = {}
    origin = trailer.get("origin")
    if isinstance(origin, list) and len(origin) > 1:
        left, top = origin[0], origin[1]
    pixels = bytearray(data[HEADER_SIZE:image_end])
    if len(pixels) < width * height:
        width = height = 0
        pixels = bytearray()

    return RawMap(
        map_id=map_id,
        frame_id=frame_id,
        frame_type=frame_type,
        robot=(robot_x, robot_y, robot_a) if (robot_x or robot_y) else None,
        charger=(charger_x, charger_y) if (charger_x or charger_y) else None,
        grid_size=grid_size,
        width=width,
        height=height,
        left=left,
        top=top,
        pixels=pixels,
        trailer=trailer,
    )


# Room type names the app uses for rooms without a custom name (type codes from Tasshack).
ROOM_TYPE_NAMES = {
    1: "Woonkamer", 2: "Hoofdslaapkamer", 3: "Studeerkamer", 4: "Keuken", 5: "Eetkamer",
    6: "Badkamer", 7: "Balkon", 8: "Gang", 9: "Bijkeuken", 10: "Inloopkast", 11: "Vergaderruimte",
    12: "Kantoor", 13: "Fitnessruimte", 14: "Speelruimte", 15: "Slaapkamer",
}


def _default_room_name(seg_id: int, info: dict[str, Any]) -> str:
    """Type name, plus the index for the 2nd, 3rd.. room of that type ("Woonkamer1"), like the app."""
    try:
        kind, index = int(info.get("type") or 0), int(info.get("index") or 0)
    except (TypeError, ValueError):
        kind, index = 0, 0
    name = ROOM_TYPE_NAMES.get(kind)
    if not name:
        return f"Kamer {seg_id}"
    return f"{name}{index}" if index > 0 else name  # same as the app: "Woonkamer1"


def _rooms(trailer: dict[str, Any]) -> dict[int, str]:
    rooms: dict[int, str] = {}
    for seg_id, info in (trailer.get("seg_inf") or {}).items():
        name = None
        if isinstance(info, dict) and info.get("name"):
            try:
                name = base64.b64decode(info["name"]).decode("utf-8")
            except ValueError:
                name = None
        rooms[int(seg_id)] = name or _default_room_name(int(seg_id), info if isinstance(info, dict) else {})
    return dict(sorted(rooms.items()))


def _room_info(trailer: dict[str, Any]) -> dict[int, RoomInfo]:
    info: dict[int, RoomInfo] = {}
    for seg_id, seg in (trailer.get("seg_inf") or {}).items():
        if not isinstance(seg, dict):
            continue
        try:
            room = RoomInfo(
                neighbors=[int(n) for n in seg.get("nei_id") or []],
                material=int(seg.get("material") or 0),
                direction=int(seg.get("direction") or 0),
            )
        except (TypeError, ValueError):
            continue
        # Some models encode wood with its direction: 3 = vertical, 4 = horizontal planks.
        if room.material in (3, 4):
            room.material, room.direction = 1, (90 if room.material == 3 else 0)
        info[int(seg_id)] = room
    return info


def _active(trailer: dict[str, Any]) -> list[int]:
    return [sa[0] for sa in trailer.get("sa") or [] if isinstance(sa, list) and sa]


def build_frame(
    raw: RawMap,
    path_mm: list[Polyline] | None = None,
    *,
    angle: int = 0,
    v3: bool | None = None,
    frame_map: bool | None = None,
    rooms: dict[int, str] | None = None,
    active: list[int] | None = None,
    overlays: dict[str, Any] | None = None,
) -> MapFrame:
    """Classify a RawMap into a renderable MapFrame."""
    grid = None
    if raw.width > 2 and raw.height > 2 and raw.grid_size > 0:
        width, height, grid_size, left, top = raw.width, raw.height, raw.grid_size, raw.left, raw.top
        classified = _classify(
            raw.pixels,
            raw.trailer,
            raw.v3 if v3 is None else v3,
            raw.trailer.get("fsm") == 1 if frame_map is None else frame_map,
        )
        pixels = bytearray()
        for row in range(height - 1, -1, -1):  # flip so row 0 is the top
            pixels += classified[row * width : (row + 1) * width]

        def to_px(mx: float, my: float) -> tuple[float, float]:
            return (round((mx - left) / grid_size, 2), round(height - 1 - (my - top) / grid_size, 2))

        grid = MapGrid(width, height, pixels, int(raw.trailer.get("mra", angle) or 0) % 360)
        if raw.charger:
            grid.charger = to_px(*raw.charger)
        if raw.robot:
            grid.robot = (*to_px(raw.robot[0], raw.robot[1]), float(raw.robot[2]))
        if path_mm is None and raw.path_string():
            path_mm = parse_path(raw.path_string())[0]
        grid.path = [[to_px(x, y) for x, y in line] for line in path_mm or [] if len(line) > 1]
        source = raw.trailer if overlays is None else overlays
        grid.zones, grid.walls, grid.obstacles = _overlays(source, to_px)
        grid.room_info = _room_info(source)

    return MapFrame(
        raw.map_id,
        rooms if rooms is not None else _rooms(raw.trailer),
        grid,
        active if active is not None else _active(raw.trailer),
        raw.frame_type,
        raw.frame_id,
    )


def decode_map_frame(raw: str, iv: str | None = None, key: str | None = None, angle: int = 0) -> MapFrame:
    """Decode one encoded map (saved map or full live frame) into a renderable MapFrame."""
    return build_frame(decode_raw(raw, iv, key), angle=angle)


class LiveMap:
    """The current map, built from a full I frame plus the P frames that follow it."""

    def __init__(self, base: RawMap) -> None:
        if base.frame_type == "P":
            raise MapDecodeError("A live map must start from a full (I) frame")
        self.base = base
        self.v3 = base.v3
        self.frame_map = base.trailer.get("fsm") == 1
        self.rooms = _rooms(base.trailer)
        self.active = _active(base.trailer)
        self.path: list[Polyline] = parse_path(base.path_string() or "")[0]
        self.overlays: dict[str, Any] = {k: base.trailer[k] for k in OVERLAY_KEYS if k in base.trailer}

    @property
    def map_id(self) -> int:
        return self.base.map_id

    @property
    def frame_id(self) -> int:
        return self.base.frame_id

    def accepts(self, frame: RawMap) -> bool:
        return frame.map_id == self.base.map_id and frame.frame_id == self.base.frame_id + 1

    def apply(self, p: RawMap) -> None:
        """Apply a P frame. Call accepts() first; out-of-order frames corrupt the image."""
        base = self.base
        if p.width and p.height and p.pixels:
            grid = base.grid_size or p.grid_size
            left = min(base.left, p.left)
            top = min(base.top, p.top)
            right = max(base.left + base.width * grid, p.left + p.width * grid)
            bottom = max(base.top + base.height * grid, p.top + p.height * grid)
            width, height = (right - left) // grid, (bottom - top) // grid

            if (width, height, left, top) != (base.width, base.height, base.left, base.top):
                data = bytearray(width * height)
                ox, oy = (base.left - left) // grid, (base.top - top) // grid
                for y in range(base.height):
                    start = (oy + y) * width + ox
                    data[start : start + base.width] = base.pixels[y * base.width : (y + 1) * base.width]
            else:
                data = base.pixels

            ox, oy = (p.left - left) // grid, (p.top - top) // grid
            v3 = self.v3 or p.v3
            for y in range(p.height):
                row = p.pixels[y * p.width : (y + 1) * p.width]
                if not any(row):
                    continue
                offset = (oy + y) * width + ox
                for x, value in enumerate(row):
                    if value:
                        i = offset + x
                        # V3 maps send the new value, older maps the difference.
                        data[i] = value if v3 else (data[i] + value) & 0xFF
            base.pixels, base.width, base.height, base.left, base.top = data, width, height, left, top
            base.grid_size = grid

        base.frame_id = p.frame_id
        base.robot = p.robot or base.robot
        base.charger = p.charger or base.charger
        self.v3 = self.v3 or p.v3
        if not self.v3:
            self.frame_map = True  # as Tasshack: after a P frame pixels use the frame map format
        if "sa" in p.trailer:
            self.active = _active(p.trailer)
        if p.trailer.get("seg_inf"):
            self.rooms = _rooms(p.trailer)
        for key in OVERLAY_KEYS:
            if key in p.trailer:
                self.overlays[key] = p.trailer[key]
        # V3 P frames send newly detected obstacles in "diff"; add them to the known ones.
        diff = p.trailer.get("diff")
        if isinstance(diff, dict) and diff.get("ai_obstacle"):
            self.overlays["ai_obstacle"] = list(self.overlays.get("ai_obstacle") or []) + list(diff["ai_obstacle"])
        if p.path_string():
            lines, continues = parse_path(p.path_string())
            if continues and lines and self.path:
                self.path[-1].extend(lines.pop(0))
            self.path.extend(lines)

    def frame(self) -> MapFrame:
        return build_frame(
            self.base,
            self.path,
            v3=self.v3,
            frame_map=self.frame_map,
            rooms=self.rooms,
            active=self.active,
            overlays=self.overlays,
        )


def parse_map_list(content: bytes, iv: str | None = None) -> MapList:
    """Parse the downloaded map list file."""
    info = json.loads(content.decode("utf-8"))
    floors: dict[int, Floor] = {}
    for index, entry in enumerate(info.get("mapstr") or [], start=1):
        frame = None
        if entry.get("map"):
            try:
                frame = decode_map_frame(entry["map"], iv, angle=int(entry.get("angle") or 0))
            except (MapDecodeError, ValueError) as err:
                _LOGGER.debug("Saved map %s not decodable: %s", index, err)
        if frame is None:
            map_id = entry.get("id") or entry.get("mapid")
            if map_id is None:
                _LOGGER.debug("Skipping map entry without id: %s", list(entry))
                continue
            frame = MapFrame(int(map_id), {}, None)
        if frame.grid:
            frame.grid.robot = None  # saved maps have no live robot position
            frame.grid.path = []
            frame.grid.obstacles = []  # obstacles belong to a cleaning run, zones/walls stay
        floors[frame.map_id] = Floor(
            map_id=frame.map_id, name=entry.get("name") or f"Floor {index}", rooms=frame.rooms, grid=frame.grid
        )

    current = info.get("curr_id")
    return MapList(current_id=int(current) if current is not None else None, floors=floors)
