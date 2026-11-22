"""Constants for the Dreame Home integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "dreame_home"

CONF_REGION: Final = "region"
CONF_DID: Final = "did"
CONF_REFRESH_TOKEN: Final = "refresh_token"

REGIONS: Final = ["eu", "us", "cn", "sg", "ru", "kr"]
DEFAULT_REGION: Final = "eu"

SCAN_INTERVAL: Final = timedelta(seconds=15)

# MIoT (siid, piid) pairs, shared by most Dreame robots (L10/L20/X-series etc.)
PROP_STATE: Final = (2, 1)
PROP_ERROR: Final = (2, 2)
PROP_BATTERY: Final = (3, 1)
PROP_CHARGING_STATUS: Final = (3, 2)
PROP_STATUS: Final = (4, 1)
PROP_CLEANING_TIME: Final = (4, 2)
PROP_CLEANED_AREA: Final = (4, 3)
PROP_SUCTION_LEVEL: Final = (4, 4)
PROP_WATER_VOLUME: Final = (4, 5)
PROP_TASK_STATUS: Final = (4, 7)
PROP_CLEANING_PROPERTIES: Final = (4, 10)
PROP_CLEANING_MODE: Final = (4, 23)
PROP_MAIN_BRUSH_LEFT: Final = (9, 2)
PROP_SIDE_BRUSH_LEFT: Final = (10, 2)
PROP_FILTER_LEFT: Final = (11, 1)
PROP_MAP_DATA: Final = (6, 1)
PROP_FRAME_INFO: Final = (6, 2)
PROP_OBJECT_NAME: Final = (6, 3)
PROP_MAP_EXTEND_DATA: Final = (6, 4)
PROP_MULTI_FLOOR_MAP: Final = (6, 7)
PROP_MAP_LIST: Final = (6, 8)

POLLED_PROPERTIES: Final = [
    PROP_STATE,
    PROP_ERROR,
    PROP_BATTERY,
    PROP_CHARGING_STATUS,
    PROP_STATUS,
    PROP_CLEANING_TIME,
    PROP_CLEANED_AREA,
    PROP_SUCTION_LEVEL,
    PROP_WATER_VOLUME,
    PROP_TASK_STATUS,
    PROP_CLEANING_MODE,
    PROP_MAIN_BRUSH_LEFT,
    PROP_SIDE_BRUSH_LEFT,
    PROP_FILTER_LEFT,
    PROP_MULTI_FLOOR_MAP,
    PROP_MAP_LIST,
]

# MIoT (siid, aiid) actions
ACTION_START: Final = (2, 1)
ACTION_PAUSE: Final = (2, 2)
ACTION_CHARGE: Final = (3, 1)
ACTION_START_CUSTOM: Final = (4, 1)
ACTION_STOP: Final = (4, 2)
ACTION_CLEAR_WARNING: Final = (4, 3)
ACTION_REQUEST_MAP: Final = (6, 1)
ACTION_UPDATE_MAP_DATA: Final = (6, 2)

# Live map refresh: while cleaning every poll cycle, otherwise this often.
LIVE_MAP_IDLE_INTERVAL: Final = 600
# While cleaning: clear the live map when no frame arrived for this long (seconds).
LIVE_MAP_STALE_AFTER: Final = 90
# Last cleaning map: check the cloud for a newer upload at most this often (seconds).
LAST_CLEANING_CHECK_INTERVAL: Final = 60
ACTION_LOCATE: Final = (7, 1)

# Switching floors: wait until the map list reports the new map as current before starting.
FLOOR_SWITCH_TIMEOUT: Final = 45
FLOOR_SWITCH_POLL: Final = 3

# Value of PROP_STATUS used with ACTION_START_CUSTOM for room cleaning
STATUS_SEGMENT_CLEANING: Final = 18

# PROP_STATE values
STATE_NAMES: Final = {
    1: "sweeping",
    2: "idle",
    3: "paused",
    4: "error",
    5: "returning",
    6: "charging",
    7: "mopping",
    8: "drying",
    9: "washing",
    10: "returning_to_wash",
    11: "building",
    12: "sweeping_and_mopping",
    13: "charging_completed",
    14: "upgrading",
    15: "clean_summon",
    16: "station_reset",
    17: "returning_install_mop",
    18: "returning_remove_mop",
    19: "water_check",
    20: "clean_add_water",
    21: "washing_paused",
    22: "auto_emptying",
    23: "remote_control",
    24: "smart_charging",
    25: "second_cleaning",
    26: "human_following",
    27: "spot_cleaning",
    28: "returning_auto_empty",
    29: "waiting_for_task",
    30: "station_cleaning",
    31: "returning_to_drain",
    32: "draining",
    33: "auto_water_draining",
    34: "emptying",
    35: "dust_bag_drying",
    36: "dust_bag_drying_paused",
    37: "heading_to_extra_cleaning",
    38: "extra_cleaning",
    97: "shortcut",
    98: "monitoring",
    99: "monitoring_paused",
}

SUCTION_LEVELS: Final = {0: "quiet", 1: "standard", 2: "strong", 3: "turbo"}
WATER_VOLUMES: Final = {1: "low", 2: "medium", 3: "high"}
CLEANING_MODES: Final = {
    0: "sweeping",
    1: "mopping",
    2: "sweeping_and_mopping",
    3: "mopping_after_sweeping",
}
CLEANING_STATES: Final = {1, 7, 12, 15, 25, 26, 27, 37, 38, 96, 101, 107, 120}
DOCKED_STATES: Final = {6, 8, 9, 13, 16, 19, 20, 22, 24, 30, 32, 33, 34, 35, 103, 104}
PAUSED_STATES: Final = {3, 21, 36, 95, 99, 102, 106, 108}
RETURNING_STATES: Final = {5, 10, 17, 18, 28, 31, 118, 121}
IDLE_STATES: Final = {2, 29}
