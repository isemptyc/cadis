"""Marine corrections restricted to explicit original CGD countries."""

import json
from importlib.resources import files

from .cgd_binary import _polygon_covers


class WaterOverrideIndex:
    def __init__(self):
        resource = files("cadis.world").joinpath("data").joinpath("water_overrides.json")
        self._by_source: dict[str, list[dict]] = {}
        for row in json.loads(resource.read_text(encoding="utf-8"))["overrides"]:
            if row["geometry"]["type"] != "Polygon":
                raise ValueError("Water overrides require Polygon geometry")
            for code in row["replace_iso2"]:
                self._by_source.setdefault(code, []).append(row)

    def contains(self, lat: float, lon: float, source_iso2: str) -> bool:
        for row in self._by_source.get(source_iso2, ()):
            west, south, east, north = row["bbox"]
            if west < lon < east and south < lat < north:
                # Shared shoreline and structure edges stay on the land side.
                if _polygon_covers(lon, lat, row["geometry"]["coordinates"], include_boundary=False):
                    return True
        return False
