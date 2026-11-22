"""Local tester for the Dreame Home API client, without Home Assistant.

Usage (from D:\\Dreame):
    .venv\\Scripts\\python tools\\dreame_test.py selftest
    .venv\\Scripts\\python tools\\dreame_test.py devices
    .venv\\Scripts\\python tools\\dreame_test.py status [--watch 10]
    .venv\\Scripts\\python tools\\dreame_test.py floors [--raw]
    .venv\\Scripts\\python tools\\dreame_test.py map [--watch 15]
    .venv\\Scripts\\python tools\\dreame_test.py mqtt [--seconds 300] [--raw]
    .venv\\Scripts\\python tools\\dreame_test.py floor Boven [--start]
    .venv\\Scripts\\python tools\\dreame_test.py start | pause | stop | dock | locate | clear
    .venv\\Scripts\\python tools\\dreame_test.py fan quiet|standard|strong|turbo
    .venv\\Scripts\\python tools\\dreame_test.py rooms 1 3 [--repeats 2]
    .venv\\Scripts\\python tools\\dreame_test.py get 4.4 4.5
    .venv\\Scripts\\python tools\\dreame_test.py set 4.4 2
    .venv\\Scripts\\python tools\\dreame_test.py action 7.1

Credentials: env vars DREAME_USERNAME / DREAME_PASSWORD, otherwise prompted.
After the first login the refresh token is cached in tools/.dreame_token.json
(no password is stored). Use --debug to see raw server responses.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib
import types
import json
import logging
import os
import sys
import time
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "custom_components" / "dreame_home"
TOKEN_FILE = Path(__file__).resolve().parent / ".dreame_token.json"


def _register_package() -> None:
    """Register custom_components/dreame_home as a package without running its __init__
    (which needs Home Assistant), so the HA-free modules can use relative imports."""
    package = types.ModuleType("dreame_home")
    package.__path__ = [str(PKG)]
    sys.modules["dreame_home"] = package


_register_package()
api = importlib.import_module("dreame_home.api")
const = importlib.import_module("dreame_home.const")
floors_mod = importlib.import_module("dreame_home.floors")

PROP_NAMES = {
    const.PROP_STATE: "state",
    const.PROP_ERROR: "error",
    const.PROP_BATTERY: "battery",
    const.PROP_CHARGING_STATUS: "charging_status",
    const.PROP_STATUS: "status",
    const.PROP_CLEANING_TIME: "cleaning_time (min)",
    const.PROP_CLEANED_AREA: "cleaned_area (m2)",
    const.PROP_SUCTION_LEVEL: "suction_level",
    const.PROP_WATER_VOLUME: "water_volume",
    const.PROP_TASK_STATUS: "task_status",
    const.PROP_CLEANING_MODE: "cleaning_mode",
    const.PROP_MAIN_BRUSH_LEFT: "main_brush_left (%)",
    const.PROP_SIDE_BRUSH_LEFT: "side_brush_left (%)",
    const.PROP_FILTER_LEFT: "filter_left (%)",
}
VALUE_NAMES = {
    const.PROP_STATE: const.STATE_NAMES,
    const.PROP_SUCTION_LEVEL: const.SUCTION_LEVELS,
    const.PROP_WATER_VOLUME: const.WATER_VOLUMES,
    const.PROP_CLEANING_MODE: const.CLEANING_MODES,
}
SIMPLE_ACTIONS = {
    "start": const.ACTION_START,
    "pause": const.ACTION_PAUSE,
    "stop": const.ACTION_STOP,
    "dock": const.ACTION_CHARGE,
    "locate": const.ACTION_LOCATE,
    "clear": const.ACTION_CLEAR_WARNING,
}


# --------------------------------------------------------------------- selftest


def _reference_spliced(obj, top):
    """Verbatim copy of Tasshack's DreameVacuumDreameHomeCloudProtocol._spliced."""
    parts = []
    for k in sorted(obj.keys()):
        v = obj[k]
        if isinstance(v, dict):
            inner = _reference_spliced(v, False)
            parts.append(f"{k}=[{inner}]" if inner else f"{k}=]")
        elif isinstance(v, list):
            if top:
                parts.append(f"{k}={json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=False)}")
        elif isinstance(v, bool):
            parts.append(f"{k}={'true' if v else 'false'}")
        elif v is None:
            parts.append(f"{k}=null")
        elif top:
            parts.append(f"{k}={v}")
        else:
            parts.append(f"{k}={json.dumps(v, ensure_ascii=False)}")
    return "&".join(parts)


def selftest() -> int:
    samples = [
        {"did": "123456"},
        {"did": "1", "keys": "2.1,3.1"},
        {"did": "1", "id": 7, "data": {"did": "1", "id": 7, "method": "get_properties",
                                         "params": [{"did": "1", "siid": 2, "piid": 1}]}},
        {"did": "1", "id": 8, "data": {"did": "1", "id": 8, "method": "action",
                                         "params": {"did": "1", "siid": 4, "aiid": 1, "in": [{"piid": 1, "value": 18}]}}},
        {"a": True, "b": None, "c": [3, {"z": 1, "y": "é"}], "d": {}, "e": {"x": False, "n": None}},
    ]
    failed = 0
    for sample in samples:
        ours, ref = api._splice(sample, True), _reference_spliced(sample, True)
        ok = ours == ref
        failed += not ok
        print(("OK  " if ok else "FAIL"), ours if ok else f"\n  ours: {ours}\n  ref:  {ref}")
    print(f"\n{len(samples) - failed}/{len(samples)} signature tests passed")
    return 1 if failed else 0


# ---------------------------------------------------------------------- helpers


def load_cache() -> dict:
    try:
        return json.loads(TOKEN_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_cache(data: dict) -> None:
    TOKEN_FILE.write_text(json.dumps(data, indent=2))


def parse_pair(text: str) -> tuple[int, int]:
    siid, _, piid = text.partition(".")
    return int(siid), int(piid)


def fmt(key, value) -> str:
    label = VALUE_NAMES.get(key, {}).get(value)
    return f"{value} ({label})" if label is not None else str(value)


async def connect(args, session) -> tuple:
    cache = load_cache()
    username = os.environ.get("DREAME_USERNAME") or cache.get("username") or input("Dreamehome e-mail: ")
    region = args.region or cache.get("region") or "eu"
    token = cache.get("refresh_token") if cache.get("username") == username else None
    password = os.environ.get("DREAME_PASSWORD", "")
    if not token and not password:
        password = getpass.getpass("Dreamehome wachtwoord: ")

    client = api.DreameCloudClient(session, username, password, region, token)
    try:
        await client.login()
    except api.DreameAuthError:
        if not token:
            raise
        print("Cached token expired, log in again.")
        client = api.DreameCloudClient(session, username, getpass.getpass("Dreamehome wachtwoord: "), region)
        await client.login()

    cache.update(username=username, region=region, refresh_token=client.refresh_token)
    save_cache(cache)
    return client, cache


async def pick_device(args, client, cache):
    did = args.did or cache.get("did")
    if not did:
        devices = [d for d in await client.get_devices() if ".vacuum." in d.model]
        if not devices:
            sys.exit("No vacuums on this account.")
        if len(devices) > 1:
            for i, d in enumerate(devices):
                print(f"[{i}] {d.name} ({d.model}) did={d.did}")
            devices = [devices[int(input("Choose device: "))]]
        did = devices[0].did
        cache["did"] = did
        save_cache(cache)
    return await client.get_device_info(did)


async def print_status(client, device) -> None:
    values = await client.get_properties(device, const.POLLED_PROPERTIES)
    print(f"\n{device.name} ({device.model})  {time.strftime('%H:%M:%S')}")
    for key in const.POLLED_PROPERTIES:
        name = PROP_NAMES.get(key, "")
        value = fmt(key, values[key]) if key in values else "-- (not supported)"
        print(f"  {key[0]:>2}.{key[1]:<3} {name:<22} {value}")


async def print_floors(client, device, raw: bool = False):
    values = await client.get_properties(device, [const.PROP_MAP_LIST, const.PROP_MULTI_FLOOR_MAP])
    print(f"multi_floor_map (6.7): {values.get(const.PROP_MULTI_FLOOR_MAP)}")
    print(f"map_list (6.8):        {values.get(const.PROP_MAP_LIST)}")
    maps_mod = importlib.import_module("dreame_home.maps")
    object_name, _ = maps_mod.parse_map_list_property(values.get(const.PROP_MAP_LIST))
    if not object_name:
        print("No map list available.")
        return None
    content = await client.get_file(device, object_name)
    if raw:
        info = json.loads(content)
        print("\nRaw map list (map data truncated):")
        print(json.dumps({k: v if k != "mapstr" else
                          [{ek: (ev[:60] + "...") if isinstance(ev, str) and len(ev) > 60 else ev
                            for ek, ev in e.items()} for e in v]
                          for k, v in info.items()}, indent=2, ensure_ascii=False))
    map_list = maps_mod.parse_map_list(content)
    print(f"\nCurrent map id: {map_list.current_id}")
    for floor in map_list.floors.values():
        marker = "*" if floor.map_id == map_list.current_id else " "
        print(f" {marker} map {floor.map_id}: {floor.name}")
        for room_id, name in floor.rooms.items():
            print(f"      room {room_id}: {name}")
    return map_list


async def run_mqtt(client, device, seconds: int, raw: bool) -> int:
    mqtt_mod = importlib.import_module("dreame_home.mqtt")
    live_mod = importlib.import_module("dreame_home.live")
    render = importlib.import_module("dreame_home.render")
    out = Path(__file__).resolve().parent / "maps" / "live.svg"
    out.parent.mkdir(exist_ok=True)
    loop = asyncio.get_running_loop()
    stamp = lambda: time.strftime("%H:%M:%S")  # noqa: E731

    def map_updated() -> None:
        frame = tracker.frame
        if frame is None or frame.grid is None:
            out.write_bytes(render.render_placeholder("Geen live kaart beschikbaar"))
            print(f"{stamp()} live map cleared ({tracker.error})")
            return
        out.write_bytes(render.render_svg(frame.grid, frame.rooms, frame.active_rooms))
        robot = frame.grid.robot
        print(f"{stamp()} live map frame {frame.frame_id} -> {out.name} | "
              f"robot={'(%.0f, %.0f)' % robot[:2] if robot else 'none'} | path lines={len(frame.grid.path)} "
              f"| {tracker.stats}")

    tracker = live_mod.LiveMapTracker(client, device, map_updated)

    def on_message(data: dict) -> None:
        if raw:
            print(f"{stamp()} RAW {json.dumps(data)[:600]}")
        if data.get("method") != "properties_changed":
            print(f"{stamp()} {data.get('method')}")
            return
        values = mqtt_mod.map_properties(data.get("params"))
        shown = []
        for key, value in values.items():
            name = PROP_NAMES.get(key, "")
            if key in ((6, 1), (6, 3)):
                shown.append(f"{key[0]}.{key[1]} map data ({len(str(value))} chars)")
            else:
                shown.append(f"{key[0]}.{key[1]} {name}={fmt(key, value)}")
        print(f"{stamp()} push: " + ", ".join(shown))
        if (6, 1) in values or (6, 3) in values:
            loop.create_task(tracker.handle_properties(values))

    def on_connection(connected: bool) -> None:
        print(f"{stamp()} MQTT {'connected' if connected else 'disconnected'} ({conn.last_error or 'ok'})")
        if connected:
            loop.create_task(tracker.request_full_map(force=True))

    conn = mqtt_mod.DreameMqtt(loop, client, device, on_message, on_connection)
    print(f"Connecting to {conn.host}:{conn.port}, topic {conn.topic}")
    await conn.async_start()
    try:
        waited = 0
        while not seconds or waited < seconds:
            await asyncio.sleep(1)
            waited += 1
            if waited == 15 and not conn.connected:
                print(f"{stamp()} still not connected after 15s: {conn.last_error or 'no answer from broker'}")
    finally:
        await conn.async_stop()
    print(f"Done. Frames: {tracker.stats}")
    return 0


async def render_maps(client, device, watch: int | None) -> int:
    render = importlib.import_module("dreame_home.render")
    maps_mod = importlib.import_module("dreame_home.maps")
    out_dir = Path(__file__).resolve().parent / "maps"
    out_dir.mkdir(exist_ok=True)
    print(f"Model {device.model}: map key {'found' if device.map_iv else 'NOT in table'}")

    map_list = await floors_mod.fetch_map_list(client, device)
    rooms = {}
    for floor in (map_list.floors.values() if map_list else []):
        if floor.grid:
            path = out_dir / f"floor_{floor.map_id}.svg"
            path.write_bytes(render.render_svg(floor.grid, floor.rooms))
            print(f"Floor '{floor.name}' -> {path}")
        else:
            print(f"Floor '{floor.name}': no image (encrypted or empty)")
        if map_list.current_id == floor.map_id:
            rooms = floor.rooms

    last_path = out_dir / "last_cleaning.svg"
    try:
        object_name = await floors_mod.fetch_last_map_object(client, device)
        if object_name:
            last = await floors_mod.frame_from_object(client, device, object_name)
            if last.grid:
                last.grid.robot = None
                last_path.write_bytes(render.render_svg(last.grid, last.rooms or rooms, last.active_rooms))
                print(f"Last cleaning (frame {last.frame_type}) -> {last_path} | path lines={len(last.grid.path)} "
                      f"| rooms cleaned={[(last.rooms or rooms).get(r, r) for r in last.active_rooms]}")
        else:
            print("Last cleaning: no uploaded map found")
    except (api.DreameError, maps_mod.MapDecodeError, ValueError) as err:
        print(f"Last cleaning: {err}")

    live_path = out_dir / "live.svg"
    while True:
        try:
            frame = await floors_mod.fetch_live_map(client, device)
        except (api.DreameError, maps_mod.MapDecodeError, ValueError) as err:
            live_path.write_bytes(render.render_placeholder("Geen live kaart beschikbaar"))
            print(f"{time.strftime('%H:%M:%S')} live map: {err}")
        else:
            live_path.write_bytes(render.render_svg(frame.grid, frame.rooms or rooms, frame.active_rooms))
            robot = frame.grid.robot
            print(f"{time.strftime('%H:%M:%S')} live map {frame.map_id} -> {live_path} | "
                  f"robot={'(%.0f, %.0f) %.0f deg' % robot if robot else 'none'} | path lines={len(frame.grid.path)}")
        if not watch:
            print("Open the .svg files in a browser.")
            return 0
        await asyncio.sleep(watch)


# ------------------------------------------------------------------------- main


async def run(args) -> int:
    async with aiohttp.ClientSession() as session:
        client, cache = await connect(args, session)
        print("Login OK")

        if args.command == "devices":
            for d in await client.get_devices():
                print(f"- {d.name} | model={d.model} | did={d.did} | online={d.online} | host={d.bind_domain}")
            if args.verbose:
                print(json.dumps([d.raw for d in await client.get_devices()], indent=2, ensure_ascii=False))
            return 0

        device = await pick_device(args, client, cache)
        device.map_iv = floors_mod.load_map_iv(device.model)

        if args.command == "map":
            return await render_maps(client, device, args.watch)

        if args.command == "mqtt":
            return await run_mqtt(client, device, args.seconds, args.raw)

        if args.command == "status":
            while True:
                await print_status(client, device)
                if not args.watch:
                    return 0
                await asyncio.sleep(args.watch)

        if args.command == "floors":
            map_list = await print_floors(client, device, args.raw)
            return 0 if map_list else 1

        if args.command == "floor":
            map_list = await floors_mod.fetch_map_list(client, device)
            if not map_list or not map_list.floors:
                print("No floors (saved maps) found.")
                return 1
            target = next((f for f in map_list.floors.values()
                           if str(f.map_id) == args.floor or f.name.casefold() == args.floor.casefold()), None)
            if target is None:
                print(f"Unknown floor '{args.floor}'. Known: {[f'{f.map_id}={f.name}' for f in map_list.floors.values()]}")
                return 1
            started = time.monotonic()
            if map_list.current_id == target.map_id:
                print(f"'{target.name}' is already the current floor.")
            else:
                print(f"Switching to '{target.name}' (map {target.map_id}), waiting for confirmation...")
                await floors_mod.switch_floor(client, device, target.map_id)
                print(f"Switch confirmed after {time.monotonic() - started:.0f}s.")
            if args.start:
                print("Starting default cleaning...")
                print(json.dumps(await client.action(device, *const.ACTION_START), indent=2))
            return 0

        if args.command in SIMPLE_ACTIONS:
            result = await client.action(device, *SIMPLE_ACTIONS[args.command])
        elif args.command == "fan":
            level = {v: k for k, v in const.SUCTION_LEVELS.items()}[args.value]
            result = await client.set_property(device, *const.PROP_SUCTION_LEVEL, level)
        elif args.command == "rooms":
            fan = (await client.get_properties(device, [const.PROP_SUCTION_LEVEL])).get(const.PROP_SUCTION_LEVEL, 1)
            selects = [[room, args.repeats, fan, args.water, i + 1 if args.sequential else 1]
                       for i, room in enumerate(args.ids)]
            payload = json.dumps({"selects": selects}, separators=(",", ":"))
            print("Sending selects:", payload)
            result = await client.action(device, *const.ACTION_START_CUSTOM, [
                {"piid": const.PROP_STATUS[1], "value": const.STATUS_SEGMENT_CLEANING},
                {"piid": const.PROP_CLEANING_PROPERTIES[1], "value": payload},
            ])
        elif args.command == "get":
            keys = [parse_pair(p) for p in args.props]
            result = await client.send_command(
                device, "get_properties", [{"did": device.did, "siid": s, "piid": p} for s, p in keys])
        elif args.command == "set":
            try:
                value = json.loads(args.value)
            except ValueError:
                value = args.value
            result = await client.set_property(device, *parse_pair(args.prop), value)
        elif args.command == "action":
            params = json.loads(args.params) if args.params else None
            result = await client.action(device, *parse_pair(args.pair), params)
        else:
            return 2

        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Dreame Home local tester")
    parser.add_argument("--debug", action="store_true", help="show raw HTTP responses")
    parser.add_argument("--region", choices=const.REGIONS, help="default: eu")
    parser.add_argument("--did", help="device id (default: cached / auto)")
    parser.add_argument("--logout", action="store_true", help="forget cached token and device")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("selftest", help="check request signing against the reference implementation")
    p = sub.add_parser("devices", help="list devices on the account")
    p.add_argument("-v", "--verbose", action="store_true", help="dump raw device JSON")
    p = sub.add_parser("status", help="show all polled properties")
    p.add_argument("--watch", type=int, metavar="SEC", help="repeat every SEC seconds")
    p = sub.add_parser("mqtt", help="connect to realtime push; live map -> tools/maps/live.svg")
    p.add_argument("--seconds", type=int, default=0, help="stop after SEC seconds (default: until Ctrl+C)")
    p.add_argument("--raw", action="store_true", help="print every raw message")
    p = sub.add_parser("map", help="render floor maps and the live map (robot + path) to tools/maps/*.svg")
    p.add_argument("--watch", type=int, metavar="SEC", help="re-render the live map every SEC seconds")
    p = sub.add_parser("floors", help="list floors (saved maps) with their rooms")
    p.add_argument("--raw", action="store_true", help="also dump the raw map list structure")
    p = sub.add_parser("floor", help="switch to a floor by name or map id")
    p.add_argument("floor")
    p.add_argument("--start", action="store_true", help="start the default cleaning after switching")
    for name in SIMPLE_ACTIONS:
        sub.add_parser(name)
    p = sub.add_parser("fan")
    p.add_argument("value", choices=list(const.SUCTION_LEVELS.values()))
    p = sub.add_parser("rooms", help="clean rooms by segment id")
    p.add_argument("ids", type=int, nargs="+")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--water", type=int, default=2)
    p.add_argument("--sequential", action="store_true", help="send order 1,2,3.. instead of 1 for every room")
    p = sub.add_parser("get", help="read raw properties, e.g. get 4.4 4.5")
    p.add_argument("props", nargs="+")
    p = sub.add_parser("set", help="write a raw property, e.g. set 4.4 2")
    p.add_argument("prop")
    p.add_argument("value")
    p = sub.add_parser("action", help="run a raw action, e.g. action 7.1")
    p.add_argument("pair")
    p.add_argument("params", nargs="?", help='JSON list, e.g. \'[{"piid":1,"value":18}]\'')

    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.WARNING, format="%(levelname)s %(message)s")
    if not args.debug:
        logging.getLogger("dreame_home").setLevel(logging.WARNING)

    if args.logout:
        TOKEN_FILE.unlink(missing_ok=True)
        print("Cache cleared.")
    if args.command == "selftest":
        return selftest()

    try:
        return asyncio.run(run(args))
    except api.DreameAuthError as err:
        print(f"Login failed: {err}")
    except api.DreameError as err:
        print(f"API error: {err}")
    except KeyboardInterrupt:
        pass
    return 1


if __name__ == "__main__":
    sys.exit(main())
