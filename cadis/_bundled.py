"""Pinned administrative datasets distributed with the Python package."""

from __future__ import annotations

import json
from pathlib import Path

from cadis.cdn.hashing import sha256_file


BUNDLED_DATASET_VERSIONS = {"VA": "v1.0.0", "AX": "v1.0.0"}


def bundled_dataset_dir(iso2: str) -> Path:
    version = BUNDLED_DATASET_VERSIONS[iso2]
    return Path(__file__).parent / "data" / f"{iso2.lower()}.admin" / version


def bundled_dataset_fingerprint(iso2: str) -> str:
    return sha256_file(bundled_dataset_dir(iso2) / "dataset_release_manifest.json")


def verify_bundled_dataset(iso2: str) -> str:
    root = bundled_dataset_dir(iso2)
    manifest = json.loads((root / "dataset_release_manifest.json").read_text(encoding="utf-8"))
    for name, expected in manifest["checksums"]["files"].items():
        path = root / name
        if path.stat().st_size != expected["size"] or sha256_file(path) != expected["sha256"]:
            raise ValueError(f"Bundled {iso2} dataset checksum mismatch for {name}.")
    return bundled_dataset_fingerprint(iso2)
