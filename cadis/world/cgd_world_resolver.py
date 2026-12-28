"""CGD-backed world resolver for cadis.world."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .cgd_backend import create_cgd_reader
from .cgd_binary import (
    CGDReader,
    FLAG_COUNTRY,
    FLAG_LANDMASS,
    FLAG_OCEAN,
    TERMINAL_ANTARCTICA,
    TERMINAL_NO_SOVEREIGN_LAND,
    TERMINAL_OPEN_SEA,
)
from .land_overrides import LandOverrideHit, LandOverrideIndex
from .water_overrides import WaterOverrideIndex


class CGDWorldResolver:
    """Resolve world context using a CGD binary dataset."""

    SOURCE = "cgd"
    OPEN_SEA_LABEL = "Open Sea"
    ANTARCTICA_LABEL = "Antarctica"
    NO_SOVEREIGN_LAND_LABEL = "No Sovereign Land"

    def __init__(self, *, cgd_path: Path):
        self._reader = create_cgd_reader(Path(cgd_path))
        self._land_overrides = LandOverrideIndex.from_bundled()
        self._water_overrides = WaterOverrideIndex()
        self._backend_name = "python" if isinstance(self._reader, CGDReader) else "native"
        self._FLAG_COUNTRY = FLAG_COUNTRY
        self._FLAG_OCEAN = FLAG_OCEAN
        self._FLAG_LANDMASS = FLAG_LANDMASS
        self._TERMINAL_OPEN_SEA = TERMINAL_OPEN_SEA
        self._TERMINAL_ANTARCTICA = TERMINAL_ANTARCTICA
        self._TERMINAL_NO_SOVEREIGN_LAND = TERMINAL_NO_SOVEREIGN_LAND

    @property
    def backend_name(self) -> str:
        return self._backend_name

    def resolve(self, lat: float, lon: float) -> dict[str, Any]:
        """Resolve point to country or world terminal state envelope."""
        resolved_at = datetime.now(timezone.utc).isoformat()
        hit = self._reader.lookup(lon, lat)
        return self._resolve_hit(hit, lat, lon, resolved_at)

    def _resolve_hit(self, hit: Any, lat: float, lon: float, resolved_at: str) -> dict[str, Any]:
        hit_context = self._world_context_from_hit(hit, resolved_at=resolved_at)
        source = (hit_context.get("country") or {}).get("iso2")
        override = self._land_overrides.lookup(lat, lon, source)
        if override is not None:
            return self._world_context_from_override(
                override,
                resolved_at=resolved_at,
            )
        # Never chain a land repair into a water correction.
        if source and self._water_overrides.contains(lat, lon, source):
            return self._world_context_from_hit(None, resolved_at=resolved_at)
        return hit_context

    def country_bbox_candidates(self, lat: float, lon: float) -> list[str]:
        """Supported-country ISO2s whose CGD bbox contains the point (most-specific first).

        Returns ``[]`` on backends that don't expose it (e.g. the native kernel).
        """
        fn = getattr(self._reader, "country_bbox_candidates", None)
        if fn is None:
            out: list[str] = []
        else:
            try:
                out = list(fn(lon, lat))
            except Exception:
                out = []
        for iso2 in self._land_overrides.country_bbox_candidates(lat, lon):
            if iso2 not in out:
                out.insert(0, iso2)
        return out

    def resolve_many_lons_lats(self, lons: object, lats: object) -> list[dict[str, Any]]:
        """Resolve a batch of lon/lat sequences, preserving input order."""
        resolved_at = datetime.now(timezone.utc).isoformat()
        lon_values = list(lons)  # type: ignore[arg-type]
        lat_values = list(lats)  # type: ignore[arg-type]
        if len(lon_values) != len(lat_values):
            raise ValueError("lons and lats must have the same length")

        if hasattr(self._reader, "lookup_many_lons_lats"):
            hits = self._reader.lookup_many_lons_lats(lon_values, lat_values)
        else:
            hits = [
                self._reader.lookup(float(lon), float(lat))
                for lon, lat in zip(lon_values, lat_values)
            ]

        return [
            self._resolve_hit(hit, float(lat), float(lon), resolved_at)
            for lon, lat, hit in zip(lon_values, lat_values, hits)
        ]

    def _world_context_from_override(self, override: LandOverrideHit, *, resolved_at: str) -> dict[str, Any]:
        return {
            "lookup_status": "ok",
            "source": self.SOURCE,
            "resolved_at": resolved_at,
            "resolution_method": "land_override",
            "country": {
                "iso2": override.iso2,
                "name": override.country_name,
            },
            "land_override": {
                "id": override.override_id,
                "name": override.override_name,
                "source": override.source,
            },
        }

    def _world_context_from_hit(self, hit: Any, *, resolved_at: str) -> dict[str, Any]:
        if hit is None:
            return {
                "lookup_status": "ok",
                "source": self.SOURCE,
                "resolved_at": resolved_at,
                "resolution_method": "open_sea",
                "world_result": {
                    "type": "open_sea",
                    "name": self.OPEN_SEA_LABEL,
                },
            }

        flags = int(hit.get("flags") or 0)
        terminal_code = int(hit.get("terminal_code") or 0)
        name = str(hit.get("name") or "")
        iso2 = str(hit.get("iso2_code") or "")

        if terminal_code == self._TERMINAL_ANTARCTICA:
            return {
                "lookup_status": "ok",
                "source": self.SOURCE,
                "resolved_at": resolved_at,
                "resolution_method": "antarctica",
                "country": {
                    "iso2": iso2 or "AQ",
                    "name": name or self.ANTARCTICA_LABEL,
                },
                "world_result": {
                    "type": "antarctica",
                    "name": self.ANTARCTICA_LABEL,
                },
            }

        if terminal_code == self._TERMINAL_NO_SOVEREIGN_LAND or (flags & self._FLAG_LANDMASS):
            return {
                "lookup_status": "ok",
                "source": self.SOURCE,
                "resolved_at": resolved_at,
                "resolution_method": "no_sovereign_land",
                "world_result": {
                    "type": "no_sovereign_land",
                    "name": name or self.NO_SOVEREIGN_LAND_LABEL,
                },
            }

        if terminal_code == self._TERMINAL_OPEN_SEA or (flags & self._FLAG_OCEAN):
            return {
                "lookup_status": "ok",
                "source": self.SOURCE,
                "resolved_at": resolved_at,
                "resolution_method": "open_sea",
                "world_result": {
                    "type": "open_sea",
                    "name": name or self.OPEN_SEA_LABEL,
                },
            }

        if flags & self._FLAG_COUNTRY and iso2:
            return {
                "lookup_status": "ok",
                "source": self.SOURCE,
                "resolved_at": resolved_at,
                "country": {
                    "iso2": iso2,
                    "name": name or iso2,
                },
            }

        return {
            "lookup_status": "ok",
            "source": self.SOURCE,
            "resolved_at": resolved_at,
            "resolution_method": "open_sea",
            "world_result": {
                "type": "open_sea",
                "name": name or self.OPEN_SEA_LABEL,
            },
        }
