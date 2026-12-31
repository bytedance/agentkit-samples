"""Validate resource references and tag readbacks for delivery reports."""

import re


def reference_id(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", value) is not None
    )


def tag_readback(address, resource_id, request_id, tags, expected):
    """Retain only expected tag names; reject duplicate values and system tags."""
    row = {
        "address": address,
        "resource_id": resource_id,
        "request_id": request_id,
        "required_keys": sorted(expected),
        "matched_keys": [],
    }
    if (
        reference_id(resource_id)
        and reference_id(request_id)
        and isinstance(tags, list)
    ):
        row["matched_keys"] = sorted(
            key
            for key, value in expected.items()
            if [
                t.get("Value")
                for t in tags
                if isinstance(t, dict)
                and t.get("Key") == key
                and str(t.get("Type", "")).lower() != "system"
            ]
            == [value]
        )
    return row


def tags_evidence(
    rows, expected, supported, unsupported, *, observed_at, inventory_error=None
):
    addresses = [row["address"] for row in rows]
    passed = (
        not inventory_error
        and bool(supported)
        and len(addresses) == len(set(addresses))
        and set(addresses) == set(supported)
        and all(row["matched_keys"] == row["required_keys"] for row in rows)
    )
    return {
        "status": "passed" if passed else "blocked",
        "code": None if passed else inventory_error or "TAG_READBACK_INCOMPLETE",
        "scope": "all-tag-capable-owned-resources",
        "required_keys": sorted(expected),
        "taggable_addresses": sorted(supported),
        "unsupported_addresses": sorted(unsupported),
        "rows": rows,
        "observed_at": observed_at,
    }
