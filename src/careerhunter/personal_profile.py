"""Load matching criteria from private deployment settings, never public repo data."""
from __future__ import annotations

import json
import os
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from .config import load_yaml

FIELDS = (
    "skills", "target_roles", "target_countries", "work_preferences",
    "languages", "experience", "preferred_sectors",
)
PATCH_SET_FIELDS = frozenset({
    "education", "expected_graduation", "career_stage", "languages",
    "salary_expectation",
})
PATCH_ENV = "CAREERHUNTER_PROFILE_PATCH_JSON"


def _load_json(encoded: str, *, label: str) -> dict[str, Any]:
    if len(encoded) > 12000:
        raise ValueError(f"{label} is too large")
    try:
        value = json.loads(encoded)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} is invalid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _validate_list(value: Any, *, name: str) -> None:
    if not isinstance(value, list) or len(value) > 70 or any(
        not isinstance(item, str) or not item.strip() or len(item) > 120
        for item in value
    ):
        raise ValueError(f"Invalid private profile list: {name}")


def _validate_profile(profile: dict[str, Any]) -> None:
    for name in FIELDS:
        _validate_list(profile.get(name, []), name=name)
    if not profile.get("skills") or not profile.get("target_roles"):
        raise ValueError("Private profile must include skills and target roles")


def apply_private_profile_patch(
    profile: dict[str, Any], encoded: str
) -> dict[str, Any]:
    """Add verified candidate evidence without replacing the existing private profile.

    An optional private JSON patch may set explicitly supported qualification fields
    and append matching List fields. Preserve the base data and case-insensitively
    deduplicate new items; bound additions without dropping existing list entries.
    """
    _validate_profile(profile)
    if not encoded.strip():
        return profile
    patch = _load_json(encoded, label="Private candidate profile patch")
    if set(patch) - {"set", "add"}:
        raise ValueError("Invalid private profile patch operation")
    set_fields = patch.get("set", {})
    add_fields = patch.get("add", {})
    if not isinstance(set_fields, dict) or set(set_fields) - PATCH_SET_FIELDS:
        raise ValueError("Invalid private profile patch set fields")
    if not isinstance(add_fields, dict) or set(add_fields) - set(FIELDS):
        raise ValueError("Invalid private profile patch add fields")
    result = dict(profile)
    for name, value in set_fields.items():
        if name == "languages":
            _validate_list(value, name=name)
        elif not isinstance(value, str) or not value.strip() or len(value) > 500:
            raise ValueError(f"Invalid private profile patch field: {name}")
        result[name] = value
    for name, value in add_fields.items():
        _validate_list(value, name=name)
        existing = list(result.get(name, []))
        seen = {item.strip().casefold() for item in existing}
        for item in value:
            normalized = item.strip()
            key = normalized.casefold()
            if key not in seen and len(existing) < 70:
                existing.append(normalized)
                seen.add(key)
        result[name] = existing
    _validate_profile(result)
    return result


def _database_patch(engine: Engine | None) -> str:
    """Read the optional owner's patch without mutating or exposing the base profile."""
    if engine is None:
        return ""
    table = "careerhunter_candidate_profile_patch"
    schema = "public" if engine.dialect.name == "postgresql" else None
    qualified = f"public.{table}" if schema else table
    with engine.connect() as connection:
        if not inspect(connection).has_table(table, schema=schema):
            return ""
        value = connection.execute(
            text(f"SELECT patch_json FROM {qualified} WHERE id = 1")
        ).scalar_one_or_none()
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Private database profile patch must be JSON text")
    return value


def load_match_profile(engine: Engine | None = None) -> dict[str, Any]:
    """Use a vetted JSON profile stored only in Render Environment.

    Local development may use the obviously labeled public sample. Hosted
    production scans must fail rather than quietly return scores for the demo.
    """
    encoded = os.environ.get("CAREERHUNTER_PROFILE_JSON", "").strip()
    if not encoded:
        if ((os.environ.get("RENDER") or os.environ.get("GITHUB_ACTIONS") == "true")
                and not os.environ.get("PYTEST_CURRENT_TEST")):
            raise RuntimeError("Private candidate profile secret is not configured")
        return load_yaml("profile.yaml")
    profile = _load_json(encoded, label="Private candidate profile")
    profile = apply_private_profile_patch(profile, os.environ.get(PATCH_ENV, ""))
    return apply_private_profile_patch(profile, _database_patch(engine))
