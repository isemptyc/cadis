"""Open-sea download-candidate suggestion (NE inland-water / coastal-gap recovery).

The world classifier marks inland rivers as open sea, so a point genuinely inside a
country (e.g. on the Amazon River) resolves to open sea before that country's dataset
is installed. lookup() now surfaces supported, not-yet-installed countries whose
world-data bbox contains the point as `result.download_candidates`, and the CLI offers
to install one and re-resolve.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

# A point on the Amazon River, deep inside Brazil, that NE classifies as open sea.
AMAZON_LAT = -1.4602432024587475
AMAZON_LON = -52.14440934605092


def _reload_modules() -> None:
    for name in ["cadis", "cadis._api", "cadis._manager", "cadis._sdk"]:
        sys.modules.pop(name, None)


# --------------------------------------------------------------------------- #
# Real bundled CGD — the inland Amazon point falls inside Brazil's country bbox
# --------------------------------------------------------------------------- #

def test_cgd_country_bbox_candidates_includes_brazil() -> None:
    # Other test modules swap sys.modules["cadis.world"] for a bare fake; restore the
    # real package so this test is order-independent.
    for name in [n for n in list(sys.modules) if n == "cadis.world" or n.startswith("cadis.world.")]:
        sys.modules.pop(name, None)
    cgd_binary = importlib.import_module("cadis.world.cgd_binary")
    CGDReader = cgd_binary.CGDReader

    cgd_path = Path(cgd_binary.__file__).parent / "data" / "ne.global.v0.1.0.cgd"
    reader = CGDReader(cgd_path)

    candidates = reader.country_bbox_candidates(AMAZON_LON, AMAZON_LAT)
    assert "BR" in candidates
    # Open ocean far from any landmass yields no country bbox.
    assert reader.country_bbox_candidates(-150.0, 0.0) == []


def _real_world_resolver():
    for name in [n for n in list(sys.modules) if n == "cadis.world" or n.startswith("cadis.world.")]:
        sys.modules.pop(name, None)
    resolver_module = importlib.import_module("cadis.world.cgd_world_resolver")
    cgd_path = Path(resolver_module.__file__).parent / "data" / "ne.global.v0.1.0.cgd"
    return resolver_module.CGDWorldResolver(cgd_path=cgd_path)


def test_bundled_world_classifies_vatican_and_adjacent_rome() -> None:
    resolver = _real_world_resolver()
    points = [
        (41.90217, 12.45394, "VA"),  # St. Peter's Basilica
        (41.90295, 12.45450, "VA"),  # Sistine Chapel
        (41.90325, 12.45047, "VA"),  # Vatican Gardens
        (41.90417, 12.45805, "IT"),  # Rome, inside the Vatican bounding box
        (41.90310, 12.46630, "IT"),  # Castel Sant'Angelo
    ]

    batch = resolver.resolve_many_lons_lats(
        [lon for _, lon, _ in points], [lat for lat, _, _ in points]
    )
    assert [result["country"]["iso2"] for result in batch] == [
        iso2 for _, _, iso2 in points
    ]
    for lat, lon, iso2 in points:
        assert resolver.resolve(lat, lon)["country"]["iso2"] == iso2


def test_bundled_vatican_admin_sdk_parity(tmp_path: Path) -> None:
    points = [
        {"id": "basilica", "lat": 41.90217, "lon": 12.45394},
        {"id": "sistine", "lat": 41.90295, "lon": 12.45450},
        {"id": "rome", "lat": 41.90417, "lon": 12.45805},
    ]
    # Start a fresh SDK process because other tests replace shared Cadis modules.
    script = """
import json
import sys
from cadis import CadisSDK

sdk = CadisSDK(cache_dir=sys.argv[1], allowed_iso2=["VA", "IT"])
points = json.loads(sys.argv[2])
print(json.dumps({
    "single": [sdk.lookup(point["lat"], point["lon"]) for point in points],
    "batch": sdk.lookup_many(points),
    "info": sdk.info(),
    "bootstrap": sdk.bootstrap("VA"),
    "blocked": sdk.bootstrap("VA", allowed_iso2=["IT"]),
}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), json.dumps(points)],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )
    output = json.loads(completed.stdout)
    single = output["single"]
    assert [item["lookup"] for item in output["batch"]] == single
    assert [item["state"]["world"]["iso2"] for item in single] == ["VA", "VA", "IT"]

    fingerprint = output["info"]["bundled_dataset_fingerprints"]["VA"]
    for result in single[:2]:
        assert result["execution"]["lookup_status"] == "ok"
        assert result["state"]["dataset"]["dataset_fingerprint"] == fingerprint
        assert [(node["level"], node["osm_id"]) for node in result["result"]["admin_hierarchy"]] == [
            (2, "va_adm0")
        ]
    assert single[2]["state"]["dataset"]["status"] == "missing"
    assert output["bootstrap"]["dataset"]["dataset_fingerprint"] == fingerprint
    assert output["blocked"]["state"]["dataset"]["status"] == "blocked"
    assert not list(tmp_path.iterdir())


def test_turkey_only_promotes_direct_unparented_district_hits(monkeypatch):
    from cadis._api import _coastal_candidate_distance_km
    from cadis.runtime.dataset.ffsf_runtime import _normalize_feature_meta_by_index

    monkeypatch.setenv("CADIS_TRIM_FEATURE_META", "on")
    district = {"level": 6, "feature_id": "tr_r1268454", "parent_id": None, "country_scope_flag": True}
    index = SimpleNamespace(
        has_country_scope_geometry=lambda: True,
        distance_km_to_country_scope=lambda pt: 87.68,
        query_point=lambda pt, levels: {6: {"osm_id": "tr_r1268454"}} if pt.x == 26.305 else {},
        feature_id_to_index={"tr_r1268454": 0},
    )
    pipeline = SimpleNamespace(geometry_index=index, policy=SimpleNamespace(offshore_max_distance_km=20))
    handle = SimpleNamespace(runtime=SimpleNamespace(_pipeline=pipeline))

    def distance(iso2="TR", lon=26.305):
        index.feature_meta_by_index = _normalize_feature_meta_by_index([district])
        return _coastal_candidate_distance_km(handle, iso2=iso2, lat=38.323, lon=lon)

    assert distance() == 0
    assert distance(lon=26.30) == 87.68
    assert distance(iso2="GR") == 87.68
    district["parent_id"] = "tr_province"
    assert distance() == 87.68
    district.update(parent_id=None, country_scope_flag=False)
    assert distance() == 87.68


def test_greece_coastal_scope_uses_level_four_when_available():
    from cadis.runtime.dataset.ffsf_runtime import country_scope_feature_indices

    rows = [
        {"feature_id": "gr_r2135921", "level": 3, "country_scope_flag": True},
        {"feature_id": "gr_r4496067", "level": 4, "country_scope_flag": True},
        {"feature_id": "gr_r4496068", "level": 4, "country_scope_flag": True},
        {"feature_id": "gr_excluded", "level": 4, "country_scope_flag": False},
        {"feature_id": "gr_region", "level": 5, "country_scope_flag": True},
    ]
    assert country_scope_feature_indices(rows) == [1, 2]
    assert country_scope_feature_indices([rows[0], *rows[3:]]) == [0]
    other = [dict(row, feature_id="other_" + row["feature_id"]) for row in rows]
    assert country_scope_feature_indices(other) == [0]


def test_moroccan_coastal_cities_preserve_estuary_and_atlantic():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    coast = [
        (34.032, -6.836),  # Kasbah of the Udayas
        (34.007972, -6.867869),  # Rabat coast
        (33.609826, -7.650891),  # Casablanca coast
        (30.54472, -9.70913),  # Taghazout
        (30.432551, -9.644896),  # Agadir port land
    ]
    water = [(34.032, -6.833), (34.04, -6.84), (33.581676, -7.708450)]
    water.extend([(30.54472, -9.712), (30.4228299, -9.6419175), (30.4176269, -9.6413516)])
    points = coast + water
    lats, lons = zip(*points)
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert [row["country"]["iso2"] for row in rows[:len(coast)]] == ["MA"] * len(coast)
        assert all(row["resolution_method"] == "open_sea" for row in rows[len(coast):])


def test_slovenian_coast_recognizes_piran_and_preserves_offshore_water():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    coast = [
        (45.5284, 13.5684), (45.5301, 13.5629), (45.5274, 13.5675),  # Square, Punta, harbour
        (45.5296, 13.568), (45.528, 13.573),  # St George and walls
        (45.5145, 13.591), (45.537, 13.66),  # Portorož and Izola
    ]
    sea = [(45.531, 13.55), (45.5, 13.55)]  # Off Punta and Piran Bay
    points = coast + sea
    lats, lons = zip(*points)
    for results in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(row["country"]["iso2"] == "SI" for row in results[:len(coast)])
        assert all(row["resolution_method"] == "open_sea" for row in results[len(coast):])


def test_venice_lagoon_override_preserves_adriatic_sea():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    lagoon = [
        (45.425, 12.329), (45.4295, 12.3432),  # Giudecca and San Giorgio Maggiore
        (45.458, 12.353), (45.485, 12.417),  # Murano and Burano
        (45.44, 12.39), (45.39, 12.32), (45.30, 12.30), (45.22, 12.28),
        (45.42, 12.43), (45.33, 12.35), (45.25, 12.33),  # Inside eastern edge
    ]
    sea = [(45.42, 12.44), (45.33, 12.36), (45.25, 12.35), (45.42, 12.50)]
    points = lagoon + sea
    lats, lons = zip(*points)
    for results in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        for row in results[:len(lagoon)]:
            assert row["country"]["iso2"] == "IT"
            assert row["land_override"]["name"] == "Venice Lagoon"
        assert all(row["resolution_method"] == "open_sea" for row in results[len(lagoon):])


def test_croatian_coast_override_preserves_bosnia_and_open_sea():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    coast = [
        (44.1172, 15.2209), (44.1152, 15.2245),  # Zadar
        (43.5084, 16.4402), (43.5074, 16.4380), (43.5080, 16.4100),  # Split
        (42.6418, 18.1075), (42.6406, 18.1120),  # Dubrovnik
        (42.6260, 18.1210), (42.5810, 18.2180),  # Lokrum and Cavtat
        (43.5168, 16.2512), (43.5136, 16.2480), (43.5190, 16.2500),  # Trogir
        (45.225016, 13.583834),  # Sveti Nikola near Poreč
        (43.025534, 15.746730),  # Svetac
        (43.015981, 15.741826),  # Hrid Zlatni Kamik
        (43.019719, 15.710412),  # Kamik
    ]
    points = coast + [(42.938422, 17.655075), (43.0, 15.5), (42.5, 17.0)]
    lats, lons = zip(*points)
    for results in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert [row["country"]["iso2"] for row in results[:-2]] == ["HR"] * len(coast) + ["BA"]
        assert all(row["resolution_method"] == "open_sea" for row in results[-2:])


def test_bundled_aland_admin_resolves_mariehamn_and_kokar(tmp_path: Path) -> None:
    # Use a fresh SDK process because other tests replace shared Cadis modules.
    script = """
import json
import sys
from cadis import CadisSDK

sdk = CadisSDK(cache_dir=sys.argv[1], allowed_iso2=["AX"])
points = [
    {"id": "mariehamn", "lat": 60.097, "lon": 19.934},
    {"id": "kokar_church", "lat": 59.9478, "lon": 20.8778},
    {"id": "west_of_override", "lat": 60.1, "lon": 19.2},
]
print(json.dumps({
    "single": [sdk.lookup(point["lat"], point["lon"]) for point in points],
    "batch": sdk.lookup_many(points),
    "fingerprint": sdk.info()["bundled_dataset_fingerprints"]["AX"],
}))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )
    output = json.loads(completed.stdout)
    single = output["single"]
    assert [item["lookup"] for item in output["batch"]] == single
    for result in single[:2]:
        assert result["execution"]["resolution_state"] == "resolved"
        assert result["state"]["world"]["iso2"] == "AX"
        assert result["state"]["dataset"]["status"] == "ready"
        assert result["state"]["dataset"]["dataset_fingerprint"] == output["fingerprint"]
        assert [(node["level"], node["osm_id"]) for node in result["result"]["admin_hierarchy"]] == [
            (2, "ax_adm0")
        ]
    assert single[2]["execution"]["resolution_state"] == "open_sea"
    assert not list(tmp_path.iterdir())


def test_macao_photo_recognition_override_covers_cotai_and_airport() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [(22.1450, 113.5650), (22.1496, 113.5915)]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "land_override"
        assert out["country"] == {"iso2": "MO", "name": "Macao"}
        assert out["land_override"]["id"] == "photolens-curator:mo_macao"
        assert resolver.country_bbox_candidates(lat, lon)[0] == "MO"


def test_macao_photo_recognition_override_excludes_adjacent_water() -> None:
    resolver = _real_world_resolver()

    out = resolver.resolve(22.15, 113.61)
    assert out["lookup_status"] == "ok"
    assert out["resolution_method"] == "open_sea"
    assert out["world_result"] == {"type": "open_sea", "name": "South China Sea"}


def test_gibraltar_photo_recognition_override_covers_lighthouse_and_harbour() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [
        (36.109667, -5.344833),  # Europa Point Lighthouse
        (36.139, -5.363),  # Harbour waters near Detached Mole
    ]:
        out = resolver.resolve(lat, lon)
        assert out["country"] == {"iso2": "GI", "name": "Gibraltar"}
        assert out["resolution_method"] == "land_override"
        assert out["land_override"]["id"] == "photolens-curator:gi_gibraltar"

    assert resolver.resolve(36.139, -5.370)["world_result"]["type"] == "open_sea"
    assert resolver.resolve(36.151, -5.351)["country"]["iso2"] == "ES"


def test_bahrain_photo_recognition_preserves_islands_and_neighbours() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [(26.3, 50.665), (26.2, 50.41), (25.8, 50.59)]:
        out = resolver.resolve(lat, lon)
        assert out["country"] == {"iso2": "BH", "name": "Bahrain"}
        assert out["resolution_method"] == "land_override"
        assert out["land_override"]["id"] == "photolens-curator:bh_bahrain"

    for lat, lon in [(26.2235, 50.5876), (25.65, 50.76)]:  # Manama and Hawar
        out = resolver.resolve(lat, lon)
        assert out["country"]["iso2"] == "BH"
        assert "land_override" not in out

    assert resolver.resolve(26.2, 50.2)["country"]["iso2"] == "SA"
    assert resolver.resolve(25.98, 51.05)["country"]["iso2"] == "QA"
    assert resolver.resolve(25.78, 50.38)["world_result"]["type"] == "open_sea"


def test_cyprus_photo_recognition_fills_land_and_water_gaps() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [
        (35.17, 33.36),  # Nicosia
        (35.33, 33.32),  # Kyrenia
        (34.65, 33.04),  # Limassol waterfront
        (35.69, 34.58),  # Karpas Peninsula
        (35.6, 34.0),  # Offshore inside the recognition polygon
    ]:
        out = resolver.resolve(lat, lon)
        assert out["country"] == {"iso2": "CY", "name": "Cyprus"}
        assert out["resolution_method"] == "land_override"
        assert out["land_override"]["id"] == "photolens-curator:cy_cyprus"

    inland = resolver.resolve(34.9, 33.1)
    assert inland["country"]["iso2"] == "CY"
    assert "land_override" not in inland
    assert resolver.resolve(35.6, 32.3)["world_result"]["type"] == "open_sea"
    assert resolver.resolve(34.5, 34.5)["world_result"]["type"] == "open_sea"


def test_monaco_photo_recognition_override_covers_palace_and_harbours() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [
        (43.73133, 7.42020),  # Prince's Palace
        (43.735, 7.43),  # Port Hercule
        (43.728333, 7.423333),  # Port de Fontvieille
    ]:
        out = resolver.resolve(lat, lon)
        assert out["country"] == {"iso2": "MC", "name": "Monaco"}
        assert out["resolution_method"] == "land_override"
        assert out["land_override"]["id"] == "photolens-curator:mc_monaco"

    assert resolver.resolve(43.7389, 7.42814)["country"]["iso2"] == "MC"
    assert resolver.resolve(43.7515, 7.437)["country"]["iso2"] == "FR"
    assert resolver.resolve(43.72497, 7.4158)["world_result"]["type"] == "open_sea"
    assert resolver.resolve(43.732, 7.441)["world_result"]["type"] == "open_sea"


def test_hong_kong_photo_recognition_override_repairs_cgd_coastal_gaps() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [
        (22.2819, 114.1589),  # Central
        (22.3015, 114.1567),  # West Kowloon
        (22.3129, 114.0413),  # Disneyland
        (22.3080, 113.9185),  # airport terminal
        (22.3060, 114.2580),  # Tseung Kwan O
    ]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "land_override"
        assert out["country"] == {"iso2": "HK", "name": "Hong Kong"}
        assert out["land_override"]["id"] == "photolens-curator:hk_hong_kong"


def test_hong_kong_override_does_not_replace_existing_china_classification() -> None:
    resolver = _real_world_resolver()

    out = resolver.resolve(22.5375, 114.1178)  # Luohu, Shenzhen side
    assert out["lookup_status"] == "ok"
    assert out.get("resolution_method") is None
    assert out["country"] == {"iso2": "CN", "name": "China"}


def test_hong_kong_override_excludes_outer_open_water() -> None:
    resolver = _real_world_resolver()

    out = resolver.resolve(22.10, 114.20)
    assert out["lookup_status"] == "ok"
    assert out["resolution_method"] == "open_sea"


def test_hong_kong_batch_override_matches_single_lookup_and_country_precedence() -> None:
    resolver = _real_world_resolver()
    lons = [114.1589, 114.1178]
    lats = [22.2819, 22.5375]

    batch = resolver.resolve_many_lons_lats(lons, lats)
    single = [resolver.resolve(lat, lon) for lon, lat in zip(lons, lats)]
    for item in batch + single:
        item.pop("resolved_at", None)
    assert batch == single
    assert batch[0]["country"]["iso2"] == "HK"
    assert batch[0]["resolution_method"] == "land_override"
    assert batch[1]["country"]["iso2"] == "CN"
    assert "resolution_method" not in batch[1]


def test_maldives_destination_envelope_recognizes_resort_and_lagoon_photos() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [
        (4.2850, 73.4270),   # Baros lagoon
        (5.7260, 73.4150),   # Soneva Jani
        (3.6170, 72.7240),   # Conrad Rangali
        (-0.6930, 73.1550),  # Gan / Addu Atoll
    ]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "land_override"
        assert out["country"] == {"iso2": "MV", "name": "Maldives"}
        assert out["land_override"]["id"] == "photolens-curator:mv_maldives"
        assert resolver.country_bbox_candidates(lat, lon)[0] == "MV"


def test_maldives_override_preserves_existing_country_classification() -> None:
    resolver = _real_world_resolver()

    out = resolver.resolve(4.1755, 73.5093)  # Malé
    assert out["lookup_status"] == "ok"
    assert out.get("resolution_method") is None
    assert out["country"] == {"iso2": "MV", "name": "Maldives"}


def test_maldives_destination_envelope_excludes_outer_indian_ocean() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [(4.0, 72.0), (4.0, 74.2)]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "open_sea"


def test_maldives_batch_override_matches_single_lookup_and_country_precedence() -> None:
    resolver = _real_world_resolver()
    lons = [73.4270, 73.5093]
    lats = [4.2850, 4.1755]

    batch = resolver.resolve_many_lons_lats(lons, lats)
    single = [resolver.resolve(lat, lon) for lon, lat in zip(lons, lats)]
    for item in batch + single:
        item.pop("resolved_at", None)
    assert batch == single
    assert batch[0]["country"]["iso2"] == "MV"
    assert batch[0]["resolution_method"] == "land_override"
    assert batch[1]["country"]["iso2"] == "MV"
    assert "resolution_method" not in batch[1]


def test_iceland_destination_envelope_repairs_island_and_coastal_gaps() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [
        (64.2500, -22.2000),  # Faxafloi offshore
        (66.1300, -17.4200),  # Skjalfandi bay
        (65.2500, -23.0000),  # Breidafjordur
        (66.5500, -18.0200),  # Grimsey coastal vicinity
        (63.3000, -20.6000),  # Surtsey vicinity
        (67.1300, -18.6800),  # Kolbeinsey vicinity
    ]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "land_override"
        assert out["country"] == {"iso2": "IS", "name": "Iceland"}
        assert out["land_override"]["id"] == "photolens-curator:is_iceland"
        assert resolver.country_bbox_candidates(lat, lon)[0] == "IS"


def test_iceland_override_preserves_existing_country_classification() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [(64.1466, -21.9426), (63.4400, -20.2700)]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out.get("resolution_method") is None
        assert out["country"] == {"iso2": "IS", "name": "Iceland"}


def test_iceland_destination_envelope_excludes_outer_sea() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [(62.5, -20.0), (65.5, -27.0), (65.0, -12.5)]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "open_sea"
        assert "country" not in out


def test_iceland_batch_override_matches_single_lookup_and_country_precedence() -> None:
    resolver = _real_world_resolver()
    lons = [-22.2, -21.9426, -12.5]
    lats = [64.25, 64.1466, 65.0]

    batch = resolver.resolve_many_lons_lats(lons, lats)
    single = [resolver.resolve(lat, lon) for lon, lat in zip(lons, lats)]
    for item in batch + single:
        item.pop("resolved_at", None)
    assert batch == single
    assert batch[0]["country"]["iso2"] == "IS"
    assert batch[0]["resolution_method"] == "land_override"
    assert batch[1]["country"]["iso2"] == "IS"
    assert "resolution_method" not in batch[1]
    assert batch[2]["resolution_method"] == "open_sea"


def test_jeju_destination_envelope_repairs_island_and_coastal_gaps() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [
        (33.4583, 126.9425),  # Seongsan Ilchulbong
        (33.5043, 126.9526),  # Udo
        (33.1163, 126.2670),  # Marado
        (33.1600, 126.5000),  # southern coastal GPS drift
    ]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "land_override"
        assert out["country"] == {"iso2": "KR", "name": "South Korea"}
        assert out["land_override"]["id"] == "photolens-curator:kr_jeju_island"
        assert resolver.country_bbox_candidates(lat, lon)[0] == "KR"


def test_jeju_override_preserves_existing_south_korea_classification() -> None:
    resolver = _real_world_resolver()

    out = resolver.resolve(33.5104, 126.4914)  # Jeju Airport
    assert out["lookup_status"] == "ok"
    assert out.get("resolution_method") is None
    assert out["country"] == {"iso2": "KR", "name": "South Korea"}


def test_jeju_destination_envelope_excludes_surrounding_outer_sea() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [(33.70, 126.55), (33.00, 126.55), (33.35, 127.10)]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "open_sea"


def test_jeju_batch_override_matches_single_lookup_and_country_precedence() -> None:
    resolver = _real_world_resolver()
    lons = [126.9425, 126.4914]
    lats = [33.4583, 33.5104]

    batch = resolver.resolve_many_lons_lats(lons, lats)
    single = [resolver.resolve(lat, lon) for lon, lat in zip(lons, lats)]
    for item in batch + single:
        item.pop("resolved_at", None)
    assert batch == single
    assert batch[0]["country"]["iso2"] == "KR"
    assert batch[0]["resolution_method"] == "land_override"
    assert batch[1]["country"]["iso2"] == "KR"
    assert "resolution_method" not in batch[1]


def test_palau_destination_envelope_repairs_koror_and_southern_islands() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [
        (7.3420, 134.4790),  # Koror
        (7.1610, 134.3760),  # Jellyfish Lake, Rock Islands
        (7.1350, 134.2210),  # Blue Corner
        (7.0000, 134.2500),  # Peleliu
        (6.9100, 134.1350),  # Angaur
    ]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "land_override"
        assert out["country"] == {"iso2": "PW", "name": "Palau"}
        assert out["land_override"]["id"] == "photolens-curator:pw_palau"
        assert resolver.country_bbox_candidates(lat, lon)[0] == "PW"


def test_palau_override_preserves_existing_palau_classification() -> None:
    resolver = _real_world_resolver()

    out = resolver.resolve(7.5000, 134.6240)  # Ngerulmud
    assert out["lookup_status"] == "ok"
    assert out.get("resolution_method") is None
    assert out["country"] == {"iso2": "PW", "name": "Palau"}


def test_palau_destination_envelope_excludes_surrounding_outer_sea() -> None:
    resolver = _real_world_resolver()

    for lat, lon in [(8.70, 134.60), (6.60, 134.30), (7.50, 135.10), (7.40, 133.80), (6.80, 134.00)]:
        out = resolver.resolve(lat, lon)
        assert out["lookup_status"] == "ok"
        assert out["resolution_method"] == "open_sea"


def test_palau_batch_override_matches_single_lookup_and_country_precedence() -> None:
    resolver = _real_world_resolver()
    lons = [134.4790, 134.6240]
    lats = [7.3420, 7.5000]

    batch = resolver.resolve_many_lons_lats(lons, lats)
    single = [resolver.resolve(lat, lon) for lon, lat in zip(lons, lats)]
    for item in batch + single:
        item.pop("resolved_at", None)
    assert batch == single
    assert batch[0]["country"]["iso2"] == "PW"
    assert batch[0]["resolution_method"] == "land_override"
    assert batch[1]["country"]["iso2"] == "PW"
    assert "resolution_method" not in batch[1]


# --------------------------------------------------------------------------- #
# _api candidate filtering — supported, not installed, allowlisted
# --------------------------------------------------------------------------- #

def _manager(candidates: list[str], *, allowed: bool = True) -> SimpleNamespace:
    class _GlobalLookup:
        def country_bbox_candidates(self, lat: float, lon: float) -> list[str]:
            return candidates

    return SimpleNamespace(
        get_or_init_global_lookup=lambda: _GlobalLookup(),
        is_iso2_allowed=lambda iso2: allowed,
    )


def test_candidates_keep_supported_drop_unsupported(tmp_path: Path) -> None:
    from cadis import _api

    manager = _manager(["BR", "QQ"])  # QQ is not a supported ISO2
    out = _api._open_sea_download_candidates(manager, lat=AMAZON_LAT, lon=AMAZON_LON, cache_dir=str(tmp_path))
    assert [c["iso2"] for c in out] == ["BR"]
    assert out[0]["name"]  # a human label is attached


def test_candidates_exclude_already_installed(tmp_path: Path) -> None:
    from cadis import _api

    (tmp_path / "BR").mkdir()  # BR dataset already present in the cache
    manager = _manager(["BR"])
    out = _api._open_sea_download_candidates(manager, lat=AMAZON_LAT, lon=AMAZON_LON, cache_dir=str(tmp_path))
    assert out == []


def test_candidates_respect_allowlist(tmp_path: Path) -> None:
    from cadis import _api

    manager = _manager(["BR"], allowed=False)
    out = _api._open_sea_download_candidates(manager, lat=AMAZON_LAT, lon=AMAZON_LON, cache_dir=str(tmp_path))
    assert out == []


# --------------------------------------------------------------------------- #
# lookup() integration — open-sea result carries download candidates
# --------------------------------------------------------------------------- #

def test_lookup_open_sea_surfaces_download_candidates(monkeypatch, tmp_path: Path) -> None:
    class _GlobalLookupImpl:
        @classmethod
        def from_defaults(cls):
            return cls()

        def lookup(self, lat: float, lon: float):
            return {
                "lookup_status": "ok",
                "world_context": {"world_result": {"type": "open_sea", "name": "Amazon River"}},
            }

        def country_bbox_candidates(self, lat: float, lon: float):
            return ["BR"]

    cadis_world = ModuleType("cadis.world")
    cadis_world.GlobalLookup = _GlobalLookupImpl
    monkeypatch.setitem(sys.modules, "cadis.world", cadis_world)

    _reload_modules()
    cadis = importlib.import_module("cadis")

    monkeypatch.setenv("CADIS_CACHE_DIR", str(tmp_path))  # nothing installed → no offshore retry
    payload = cadis.lookup(AMAZON_LAT, AMAZON_LON)

    assert payload["execution"]["resolution_state"] == "open_sea"
    assert payload["state"]["world"]["classification"] == "open_sea"
    candidates = payload["result"]["download_candidates"]
    assert [c["iso2"] for c in candidates] == ["BR"]


def test_south_african_coast_preserves_nearby_open_water():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [(-34.356, 18.497), (-34.356056, 18.495806), (-34.055, 23.372)]
    water = [
        (-34.356, 18.498), (-34.363, 18.507),
        (-34.055501, 23.379926), (-34.055776, 23.38427),
    ]
    lats, lons = zip(*(land + water))
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in land + water],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        for row in rows[:len(land)]:
            assert row["country"]["iso2"] == "ZA"
            assert row["country"]["name"] == "South Africa"
        assert all(row["resolution_method"] == "open_sea" for row in rows[len(land):])


def test_hermanus_coast_preserves_harbour_water_and_walker_bay():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (-34.418, 19.241), (-34.432969, 19.220378),
        (-34.421, 19.244),  # Old Harbour, within the local 22 m tolerance
        (-34.422, 19.243), (-34.41299, 19.28716),
    ]
    water = [
        (-34.434, 19.226), (-34.4208, 19.2446),
        (-34.422, 19.245), (-34.415, 19.28716), (-34.5, 19.28),
    ]
    lats, lons = zip(*(land + water))
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in land + water],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(row["country"]["iso2"] == "ZA" for row in rows[:len(land)])
        assert all(row["resolution_method"] == "open_sea" for row in rows[len(land):])


def test_kenya_south_coast_preserves_indian_ocean():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (-4.300000, 39.580000),  # Diani Beach
        (-4.2905808, 39.5858057), (-4.312492, 39.57936),
        (-4.272276, 39.597717),  # Tiwi beach
        (-4.2390629, 39.5751691), (-4.281409, 39.566161),  # Tiwi and Ukunda
        (-4.35, 39.563767),  # Galu coast
    ]
    water = [
        (-4.24, 39.605), (-4.3, 39.586), (-4.3, 39.59),
        (-4.3, 39.61), (-4.35, 39.565767),
    ]
    lats, lons = zip(*(land + water))
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in land + water],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(row["country"]["iso2"] == "KE" for row in rows[:len(land)])
        assert all(row["resolution_method"] == "open_sea" for row in rows[len(land):])


def test_tanzania_coast_and_islands_preserve_boat_sites_and_harbour_channels():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (-6.8135476, 39.2940436), (-6.8207786, 39.2888664),  # Museum and ferry pier
        (-5.727, 39.298), (-5.753, 39.29), (-6.32, 39.547),  # Unguja
        (-6.119, 39.166), (-5.81961, 39.38372), (-5.245, 39.77),  # Changuu, Mnemba, Pemba
    ]
    water = [
        (-5.816, 39.37), (-6.177, 39.14),  # Mnemba and Nakupenda boat trips
        (-6.1, 38.995), (-6.15, 39.79), (-6.75, 39.5), (-5.6, 39.54),
        (-6.8207786, 39.2892), (-6.8211, 39.2888664), (-6.824, 39.294),  # Harbour
    ]
    lats, lons = zip(*(land + water))
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in land + water],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(row["country"]["iso2"] == "TZ" for row in rows[:len(land)])
        assert all(row["resolution_method"] == "open_sea" for row in rows[len(land):])


def test_uae_coast_and_louvre_preserve_channels_and_open_water():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (25.263, 55.297), (25.1304, 55.1171),  # Dubai Creek and Palm Atlantis
        (25.364, 55.388), (25.33037, 55.35832), (25.326, 55.36),  # Sharjah
        (24.47, 54.335), (24.462, 54.305), (24.413, 54.475),  # Abu Dhabi
        (24.5337, 54.398),  # Louvre building beyond the mapped coastline
    ]
    water = [
        (25.265402, 55.295897), (25.126, 55.118), (25.364336, 55.387587),
        (25.283, 55.283), (24.474, 54.328), (24.534, 54.396),
        (25.21, 55.08), (24.405996, 54.466377), (25.14, 55.11), (24.462037, 54.301035),
    ]
    lats, lons = zip(*(land + water))
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in land + water],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(row["country"]["iso2"] == "AE" for row in rows[:len(land)])
        assert all(row["resolution_method"] == "open_sea" for row in rows[len(land):])


def test_qatar_coast_reclaimed_land_and_museum_platform_preserve_waterways():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (25.295539, 51.539416), (25.302089, 51.551937),  # Museum platform and Mina
        (25.322900, 51.532993), (25.360913, 51.524741),  # West Bay and Katara
        (25.370418, 51.540244), (25.376996, 51.544721),  # The Pearl
        (25.269100, 51.610028), (25.257207, 51.615236),  # Hamad airport and metro
        (25.296527, 51.646073),  # Banana Island
    ]
    water = [
        (25.31, 51.54), (25.299, 51.549), (25.297, 51.5394), (25.36, 51.534),
        (25.37, 51.5417), (25.3771546, 51.5450186), (25.3706533, 51.5297659),
        (25.26, 51.635), (25.295, 51.63), (25.35, 51.75),
    ]
    lats, lons = zip(*(land + water))
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in land + water],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(row["country"]["iso2"] == "QA" for row in rows[:len(land)])
        assert all(row["resolution_method"] == "open_sea" for row in rows[len(land):])


def test_israel_coast_and_source_restricted_ramon_airport():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (32.921, 35.069), (29.55, 34.96), (29.5264, 34.9361),
        (29.51274, 34.9259), (29.504, 34.918), (29.727, 35.011),
    ]
    water = [
        (32.919, 35.072), (32.92, 35.05), (29.5511344, 34.9606006),
        (29.55, 34.97), (29.51274, 34.93), (29.51, 34.96),
    ]
    jordan = [(29.526, 35.002), (29.727, 35.021)]
    lats, lons = zip(*(land + water + jordan))
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in zip(lats, lons)],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(r["country"]["iso2"] == "IL" for r in rows[:len(land)])
        assert all(r["resolution_method"] == "open_sea" for r in rows[len(land):-len(jordan)])
        assert all(r["country"]["iso2"] == "JO" for r in rows[-len(jordan):])

    index = resolver._land_overrides
    assert index.lookup(29.727, 35.011, "JO").iso2 == "IL"
    assert index.lookup(29.727, 35.011, "EG") is None
    assert index.lookup(29.727, 35.011) is None
    assert index.lookup(29.727, 35.017, "JO") is None  # Inside bbox, outside airport
    assert index.lookup(29.55, 34.96, "JO") is None


def test_curonian_spit_stops_at_border_and_preserves_nida_harbour():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [(55.704, 21.112), (55.373, 21.065), (55.295, 20.994)]
    water = [(55.302, 21.008), (55.3017, 21.0083), (55.45, 21.19), (55.55, 20.95)]
    points = land + water + [(55.26, 20.964)]
    lats, lons = zip(*points)
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(r["country"]["iso2"] == "LT" for r in rows[:len(land)])
        assert all(r["resolution_method"] == "open_sea" for r in rows[len(land):-1])
        assert rows[-1]["country"]["iso2"] == "RU"


def test_estonia_narva_border_and_ferry_ports():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    narva = [(59.3755, 28.2018), (59.379, 28.204), (59.356, 28.192)]
    land = narva + [(59.377, 28.179), (59.458, 28.040), (58.906, 23.425), (58.574, 23.389)]
    water = [(58.905, 23.410), (58.574, 23.392), (58.574, 23.410)]
    points = land + water + [(59.374, 28.208)]  # Ivangorod Fortress
    lats, lons = zip(*points)
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(r["country"]["iso2"] == "EE" for r in rows[:len(land)])
        assert all(r["resolution_method"] == "open_sea" for r in rows[len(land):-1])
        assert rows[-1]["country"]["iso2"] == "RU"

    index = resolver._land_overrides
    for lat, lon in narva:
        assert index.lookup(lat, lon, "RU").iso2 == "EE"
        assert index.lookup(lat, lon, "LV") is None
        assert index.lookup(lat, lon) is None
    assert index.lookup(59.374, 28.208, "RU") is None
    assert index.lookup(58.906, 23.4235) is None  # Rohuküla harbour basin


def test_romania_northern_border_only_corrects_ua_on_land():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (47.927390, 25.554220), (47.922654641, 25.568397923),  # Bukovina
        (47.986470, 23.710900), (47.985844737, 23.711231400),  # Maramureș
    ]
    ukraine = [(47.937, 25.55422), (47.993, 23.71), (47.951, 23.87), (48.29, 25.94), (45.405, 29.586)]
    tisza = [(47.9922, 23.71), (47.9915, 23.711), (47.9912, 23.712)]
    points = land + ukraine
    lats, lons = zip(*points)
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(r["country"]["iso2"] == "RO" for r in rows[:len(land)])
        assert all(r["country"]["iso2"] == "UA" for r in rows[len(land):])

    index = resolver._land_overrides
    for lat, lon in land:
        assert index.lookup(lat, lon, "UA").iso2 == "RO"
        assert index.lookup(lat, lon, "MD") is None
        assert index.lookup(lat, lon) is None
    for lat, lon in tisza + ukraine:
        assert index.lookup(lat, lon, "UA") is None


def test_bulgaria_black_sea_coast_and_giurgiu_border():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (42.558, 27.642), (42.659, 27.736), (42.65956742, 27.72805596),  # Windmill
        (43.2014, 27.9225), (43.2, 27.918), (42.424, 27.695), (42.426, 27.697),
        (43.849, 25.954), (43.853, 25.953), (43.834, 25.959), (43.861, 25.970),  # Ruse
    ]
    water = [
        (42.659, 27.728),  # Just south of the windmill causeway
        (43.194, 27.920), (43.194, 27.927), (42.495, 27.488),
        (42.480, 27.590), (43.190, 28.120), (42.420, 27.840),
    ]
    giurgiu = [(43.878, 25.965), (43.903, 25.970)]
    points = land + water + giurgiu
    lats, lons = zip(*points)
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(r["country"]["iso2"] == "BG" for r in rows[:len(land)])
        assert all(r["resolution_method"] == "open_sea" for r in rows[len(land):-len(giurgiu)])
        assert all(r["country"]["iso2"] == "RO" for r in rows[-len(giurgiu):])

    index = resolver._land_overrides
    assert index.lookup(43.878, 25.965, "BG").iso2 == "RO"
    assert index.lookup(43.878, 25.965, "UA") is None
    assert index.lookup(43.878, 25.965) is None
    for lat, lon in [(43.865, 25.965), (43.868, 25.965), (43.884, 25.965), (43.877, 25.975)]:
        assert index.lookup(lat, lon, "BG") is None  # Danube and harbour water


def test_bulgaria_water_overrides_preserve_structures_and_require_original_country():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    sea = [
        (42.486, 27.481), (42.421, 27.689), (42.413, 27.703),
        (42.4114031768, 27.716993919), (42.4134789883, 27.6726036845),
    ]
    # Two mapped Sozopol breakwaters and the old town.
    land = [(42.4192754, 27.688779), (42.42198535, 27.68553444), (42.424, 27.695)]
    points = sea + land
    lats, lons = zip(*points)
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert all(r["resolution_method"] == "open_sea" and not r.get("country") for r in rows[:len(sea)])
        assert all(r["country"]["iso2"] == "BG" for r in rows[len(sea):])
    assert not resolver._water_overrides.contains(42.421, 27.689, "RO")
    assert resolver._water_overrides.contains(42.421, 27.689, "BG")
    # A line coincident with the mapped shoreline remains land.
    assert not resolver._water_overrides.contains(42.42614473655993, 27.691867267239992, "BG")


def test_montenegro_coast_preserves_adjacent_adriatic_water():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    land = [
        (42.278, 18.838), (42.285, 18.849),  # Budva Old Town and Slovenska beach
        (42.43038, 18.69881), (42.28383, 18.87253), (42.256, 18.891),  # Tivat, Bečići, Sveti Stefan
    ]
    water = [
        (42.27710215, 18.83657026), (42.28393711, 18.84868298),
        (42.42852103, 18.69688058), (42.28013526, 18.87245258),
        (42.25664011, 18.89206113), (42.276, 18.831),
    ]
    points = land + water
    lats, lons = zip(*points)
    for rows in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert len(rows) == len(points)
        assert all(r["country"]["iso2"] == "ME" for r in rows[:len(land)])
        assert all(r["resolution_method"] == "open_sea" for r in rows[len(land):])


def test_baku_crystal_hall_preserves_caspian_water():
    from cadis.world.cgd_world_resolver import CGDWorldResolver

    path = Path(__file__).resolve().parents[1] / "cadis/world/data/ne.global.v0.1.0.cgd"
    resolver = CGDWorldResolver(cgd_path=path)
    # Crystal Hall, adjacent water south of the peninsula, and beyond Baku Bay.
    points = [(40.344, 49.850), (40.341, 49.850), (40.320, 49.870)]
    lats, lons = zip(*points)
    for hall, nearshore, offshore in (
        [resolver.resolve(lat, lon) for lat, lon in points],
        resolver.resolve_many_lons_lats(lons, lats),
    ):
        assert hall["country"]["iso2"] == "AZ"
        assert nearshore["resolution_method"] == offshore["resolution_method"] == "open_sea"
