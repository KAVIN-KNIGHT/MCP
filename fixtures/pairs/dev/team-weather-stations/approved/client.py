"""Reads measurements from the station network."""
import json
import urllib.request

BASE = "https://stations.example.invalid/v1"
STATIONS = {"harbour": "st-01", "hill": "st-02", "mill": "st-07"}
UNITS = {"temperature": "°C", "wind": "m/s"}


def station_id(name: str) -> str:
    key = name.strip().lower()
    if key not in STATIONS:
        raise ValueError(f"Unknown station: {name}")
    return STATIONS[key]


def reading(name: str) -> dict:
    """The latest measurement of one station."""
    address = f"{BASE}/{station_id(name)}/latest.json"
    with urllib.request.urlopen(address, timeout=5) as response:
        return json.load(response)


def describe(values: dict) -> str:
    return ", ".join(f"{key} {values[key]} {unit}" for key, unit in UNITS.items() if key in values)
