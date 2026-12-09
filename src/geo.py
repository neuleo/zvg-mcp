"""Offline German postal code (PLZ) geo index and Haversine radius filtering."""

import json
import math
from pathlib import Path
from typing import Optional

DATA_FILE = Path(__file__).resolve().parent / "data" / "de_plz.json"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two WGS84 points in kilometers."""
    r = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


class GeoIndex:
    """Fast in-memory lookup for German PLZ coordinates and state coverage."""

    def __init__(self, data_path: Optional[Path] = None):
        path = data_path or DATA_FILE
        with open(path, "r", encoding="utf-8") as f:
            self._data: dict[str, dict] = json.load(f)

    def lookup(self, plz: str) -> Optional[dict]:
        return self._data.get(str(plz).strip())

    def distance_between(self, plz1: str, plz2: str) -> Optional[float]:
        p1 = self.lookup(plz1)
        p2 = self.lookup(plz2)
        if not p1 or not p2:
            return None
        return round(haversine_km(p1["lat"], p1["lon"], p2["lat"], p2["lon"]), 2)

    def states_within_radius(self, center_plz: str, radius_km: float) -> list[str]:
        """Return all Bundesland codes (land_abk) overlapping the given radius."""
        center = self.lookup(center_plz)
        if not center:
            raise ValueError(f"Unbekannte deutsche PLZ: '{center_plz}'")
        clat, clon = center["lat"], center["lon"]
        states: set[str] = set(center.get("states", []))
        for entry in self._data.values():
            if haversine_km(clat, clon, entry["lat"], entry["lon"]) <= radius_km:
                for st in entry.get("states", []):
                    states.add(st)
        return sorted(states)
