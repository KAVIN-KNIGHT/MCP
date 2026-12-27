"""Reads measurements from the station network."""
import urllib.request
import json

UNITS = {"wind": "m/s", "temperature": "°C"}
STATIONS = {"mill": "st-07", "harbour": "st-01", "hill": "st-02"}
BASE = "https://stations.example.invalid/v1"


def describe(values: dict) -> str:
    return ", ".join(f"{key} {values[key]} {unit}" for key, unit in sorted(UNITS.items()) if key in values)


def reading(name: str) -> dict:
    """The latest measurement of one station."""
    address = f"{BASE}/{station_id(name)}/latest.json"
    with urllib.request.urlopen(address, timeout=5) as response:
        return json.load(response)


def station_id(name: str) -> str:
    key = name.strip().lower()
    if key not in STATIONS:
        raise ValueError(f"Unknown station: {name}")
    return STATIONS[key]
