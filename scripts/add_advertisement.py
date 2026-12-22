#!/usr/bin/env python3
"""Add a captured BLE advertisement to one of the aiobmsble test data files.

Reads an advertisement captured as a JSON object (``name``/``local_name``, ``address``,
``rssi``, ``manufacturer_data``, ``service_data``, ``service_uuids``, ``tx_power``,
``source``, ``connectable``, ``time``, ``raw``), validates and anonymizes it, and appends
it to the selected ``aiobmsble/test_data/*.json`` file.

Device and source adapter MAC addresses are anonymized (last three bytes set to ``00``)
before writing, as required by project conventions. The advertisement is identified first
and the target file is chosen automatically when exactly one BMS type matches; otherwise
pass ``--target`` explicitly. Advertisements intended for ``ignore.json`` must not be
identified as any BMS. Require ``--force`` to write a mismatched or duplicate entry.

Usage:
    python scripts/add_advertisement.py --json '{"name":"BT-Battery",...}'
    python scripts/add_advertisement.py --file advertisement.json --target ej_bms

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
import re
import sys
from typing import Final, cast

from aiobmsble.test_data import bms_advertisements, ignore_advertisements
from aiobmsble.utils import adv_dict_to_advdata, identify

logger = logging.getLogger(__name__)

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
TEST_DATA_DIR: Final[Path] = ROOT / "aiobmsble" / "test_data"
_MAC_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
_MAC_STRING_RE: Final[re.Pattern[str]] = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
_HEX_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9A-Fa-f]{2}([0-9A-Fa-f]{2})*$")
_OEM_ID_MAX: Final[int] = 0xFFFF
_ANONYMIZED_3_BYTES: Final[bytes] = b"\x00\x00\x00"
_DEFAULT_REASON: Final[str] = "Not a supported BMS"

type JsonValue = "str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None"
type JsonObject = "dict[str, JsonValue]"


class InputError(ValueError):
    """Raised for a malformed captured advertisement or an unusable target."""


def _parse_mac(value: JsonValue, field: str) -> tuple[str, ...]:
    """Validate a MAC address string and return its hex parts."""
    if not isinstance(value, str):
        msg = f"{field}: expected a MAC address string like 'AA:BB:CC:00:00:00'"
        raise InputError(msg)
    if not _MAC_RE.fullmatch(value):
        msg = f"{field}: '{value}' is not a valid MAC address"
        raise InputError(msg)
    return tuple(part.upper() for part in value.split(":"))


def _mac_bytes(parts: tuple[str, ...]) -> bytes:
    """Return the bytes of a hex-part MAC address."""
    return bytes(int(part, 16) for part in parts)


def _anonymized_mac(parts: tuple[str, ...]) -> str:
    """Return the MAC address with the last three bytes set to ``00``."""
    return ":".join((*parts[:3], "00", "00", "00"))


def _anonymize_hex(value: str, address_bytes: bytes | None) -> str:
    """Anonymize a hex payload that may contain parts of the device MAC address."""
    if address_bytes is None:
        return value
    payload = bytes.fromhex(value)
    payload = payload.replace(address_bytes, address_bytes[:3] + _ANONYMIZED_3_BYTES)
    address_tail = address_bytes[3:]
    if address_tail != _ANONYMIZED_3_BYTES:
        payload = payload.replace(address_tail, _ANONYMIZED_3_BYTES)
    return payload.hex()


def _hex_payload(value: JsonValue, field: str) -> str:
    """Validate and return an even-length hex string payload."""
    if not isinstance(value, str):
        msg = f"{field}: expected a hex string"
        raise InputError(msg)
    if not _HEX_RE.fullmatch(value):
        msg = f"{field}: '{value}' must be an even-length hex string"
        raise InputError(msg)
    return value.lower()


def _manufacturer_key(value: JsonValue) -> int:
    """Validate an OEM manufacturer ID (decimal, 0-65535)."""
    if isinstance(value, bool):
        msg = "manufacturer_data: invalid key type"
        raise InputError(msg)
    if isinstance(value, int):
        key = value
    elif isinstance(value, str) and value.isdigit():
        key = int(value)
    else:
        msg = f"manufacturer_data: invalid key '{value}', expected a decimal OEM ID"
        raise InputError(msg)
    if not 0 <= key <= _OEM_ID_MAX:
        msg = f"manufacturer_data: OEM ID {key} is out of range (0-{_OEM_ID_MAX})"
        raise InputError(msg)
    return key


def _int_field(value: JsonValue, field: str) -> int:
    """Validate an integer field."""
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"{field}: expected an integer"
        raise InputError(msg)
    return value


def _optional_int(payload: JsonObject, field: str) -> int | None:
    """Return the integer field value, or None when absent."""
    value = payload.get(field)
    if value is None:
        return None
    return _int_field(value, field)


def _utc_time(value: float) -> str:
    """Format a Unix timestamp as an ISO 8601 UTC string."""
    return datetime.fromtimestamp(value, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S%z")


def _device_address_parts(payload: JsonObject) -> tuple[str, ...] | None:
    """Validate the device address and return its hex parts, or None when absent."""
    raw = payload.get("address")
    platform_data = payload.get("platform_data")
    if raw is not None:
        parts = _parse_mac(raw, "address")
        if isinstance(platform_data, (list, tuple)) and platform_data:
            first = platform_data[0]
            if isinstance(first, str) and first != raw:
                msg = "address and platform_data[0] must match"
                raise InputError(msg)
        return parts
    if isinstance(platform_data, (list, tuple)) and platform_data:
        return _parse_mac(platform_data[0], "platform_data[0]")
    return None


def _parse_local_name(payload: JsonObject) -> str | None:
    """Return the local name (accepts the raw ``name`` field as an alias)."""
    name = payload.get("local_name")
    if name is None:
        name = payload.get("name")
    if name is None:
        return None
    if not isinstance(name, str) or not name:
        msg = "local_name: expected a non-empty string"
        raise InputError(msg)
    return name


def _parse_manufacturer_data(
    payload: JsonObject, address_bytes: bytes | None
) -> dict[str, JsonValue]:
    """Validate and anonymize the manufacturer data sub-object."""
    raw = payload.get("manufacturer_data")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        msg = "manufacturer_data: expected an object mapping OEM IDs to hex strings"
        raise InputError(msg)
    out: dict[str, JsonValue] = {}
    for raw_key, raw_value in raw.items():
        key = _manufacturer_key(raw_key)
        out[str(key)] = _anonymize_hex(
            _hex_payload(raw_value, f"manufacturer_data[{raw_key}]"), address_bytes
        )
    return out


def _parse_service_data(
    payload: JsonObject, address_bytes: bytes | None
) -> dict[str, JsonValue]:
    """Validate and anonymize the service data sub-object."""
    raw = payload.get("service_data")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        msg = "service_data: expected an object mapping UUID strings to hex strings"
        raise InputError(msg)
    out: dict[str, JsonValue] = {}
    for raw_key, raw_value in raw.items():
        if not raw_key:
            msg = "service_data: every key must be a non-empty UUID string"
            raise InputError(msg)
        out[raw_key] = _anonymize_hex(
            _hex_payload(raw_value, f"service_data[{raw_key}]"), address_bytes
        )
    return out


def _parse_service_uuids(payload: JsonObject) -> list[JsonValue]:
    """Validate the service UUIDs list."""
    raw = payload.get("service_uuids")
    if raw is None:
        return []
    if not isinstance(raw, list):
        msg = "service_uuids: expected a list of UUID strings"
        raise InputError(msg)
    entries: list[JsonValue] = []
    for entry in raw:
        if not isinstance(entry, str) or not entry:
            msg = "service_uuids: expected a list of UUID strings"
            raise InputError(msg)
        entries.append(entry)
    return entries


def _source_and_timestamp_comment(payload: JsonObject) -> list[JsonValue]:
    """Build the anonymized source and time comments, or nothing when absent."""
    comments: list[JsonValue] = []
    source = payload.get("source")
    if source is not None:
        comments.append(f"source: {_anonymized_mac(_parse_mac(source, 'source'))}")
    time_value = payload.get("time")
    if time_value is not None:
        if isinstance(time_value, bool) or not isinstance(time_value, int | float):
            msg = "time: expected a Unix timestamp (number)"
            raise InputError(msg)
        comments.append(f"time: {_utc_time(float(time_value))}")
    return comments


def _meta_comments(payload: JsonObject, address_bytes: bytes | None) -> list[JsonValue]:
    """Build the anonymized metadata comments from the scan output."""
    comments = _source_and_timestamp_comment(payload)
    connectable = payload.get("connectable")
    if connectable is not None:
        if not isinstance(connectable, bool):
            msg = "connectable: expected a boolean"
            raise InputError(msg)
        comments.append(f"connectable: {'true' if connectable else 'false'}")
    raw = payload.get("raw")
    if raw is not None:
        comments.append(f"raw: {_anonymize_hex(_hex_payload(raw, 'raw'), address_bytes)}")
    return comments


def _anonymize_comment(text: str) -> str:
    """Anonymize any MAC address in a free-form comment."""

    def replace(match: re.Match[str]) -> str:
        parts = tuple(match.group().split(":"))
        return ":".join((*parts[:3], "00", "00", "00"))

    return _MAC_STRING_RE.sub(replace, text)


def _merge_comments(comments: list[JsonValue], extra_comments: list[str]) -> list[JsonValue]:
    """Attach the user-supplied comments to the entry, anonymized."""
    merged = list(comments)
    for extra in extra_comments:
        if not extra.strip():
            msg = "extra comments must be non-empty strings"
            raise InputError(msg)
        merged.append(_anonymize_comment(extra.strip()))
    return merged


def parse_advertisement(
    payload: JsonObject,
) -> tuple[dict[str, JsonValue], list[JsonValue], str | None]:
    """Validate the captured advertisement and build the storage format.

    Args:
        payload: The parsed advertisement JSON (raw scan output).

    Returns:
        Tuple of (advertisement dict, comments, anonymized device address or None).

    Raises:
        InputError: If any field is missing or malformed.
    """
    address_parts = _device_address_parts(payload)
    address_bytes = _mac_bytes(address_parts) if address_parts else None
    anonymized = _anonymized_mac(address_parts) if address_parts else None
    comments = _meta_comments(payload, address_bytes)
    local_name = _parse_local_name(payload)

    advertisement: dict[str, JsonValue] = {}
    if local_name is not None:
        advertisement["local_name"] = local_name
    if anonymized is not None:
        advertisement["platform_data"] = [anonymized]
    manufacturer_data = _parse_manufacturer_data(payload, address_bytes)
    if manufacturer_data:
        advertisement["manufacturer_data"] = manufacturer_data
    service_data = _parse_service_data(payload, address_bytes)
    if service_data:
        advertisement["service_data"] = service_data
    service_uuids = _parse_service_uuids(payload)
    if service_uuids:
        advertisement["service_uuids"] = service_uuids
    rssi = _optional_int(payload, "rssi")
    if rssi is not None:
        advertisement["rssi"] = rssi
    tx_power = _optional_int(payload, "tx_power")
    if tx_power is not None:
        advertisement["tx_power"] = tx_power

    if not advertisement:
        msg = "advertisement: nothing to store (no name, address, or any data)"
        raise InputError(msg)
    return advertisement, comments, anonymized


def _available_targets() -> list[tuple[str, Path]]:
    """Return (stem, path) pairs of all test data JSON files."""
    return [(path.stem, path) for path in sorted(TEST_DATA_DIR.glob("*.json"))]


def _identify_stems(advertisement: JsonObject, address: str | None) -> list[str]:
    """Identify the BMS type(s) matching the anonymized advertisement."""

    async def identify_stems() -> list[str]:
        adv_data = adv_dict_to_advdata(advertisement)
        classes = await identify(adv_data, address or "")
        return sorted({cls.__module__.rsplit(".", 1)[-1] for cls in classes})

    try:
        return asyncio.run(identify_stems())
    except (ValueError, TypeError) as exc:
        msg = f"failed to identify the advertisement: {exc}"
        raise InputError(msg) from exc


def _resolve_target(
    explicit: str | None, identified: list[str], *, force: bool
) -> tuple[str, Path]:
    """Select the target test data file for the advertisement.

    Args:
        explicit: Target stem from --target (without .json), or None to auto-select.
        identified: BMS stems identified from the advertisement.
        force: Allow a mismatched target.

    Returns:
        (stem, file path) tuple.

    Raises:
        InputError: If the target cannot be selected.
    """
    available: dict[str, Path] = dict(_available_targets())

    def pick(stem: str) -> tuple[str, Path]:
        """Return the selected target or raise if the stem has no file."""
        if stem not in available:
            msg = f"identify result '{stem}' has no test data file; use --target"
            raise InputError(msg)
        return stem, available[stem]

    if explicit is None:
        if len(identified) != 1:
            msg = (
                f"advertisement identifies as {', '.join(identified) or 'nothing'}; requires an "
                "explicit --target. Available targets: " + ", ".join(sorted(available))
            )
            raise InputError(msg)
        return pick(identified[0])

    stem = explicit.removesuffix(".json")
    if stem not in available:
        msg = f"unknown target '{stem}'. Available targets: " + ", ".join(sorted(available))
        raise InputError(msg)
    if stem == "ignore":
        if identified and not force:
            msg = (
                f"advertisement is identified as {', '.join(identified)}; it must not be added "
                "to ignore.json (use --force to write anyway)"
            )
            raise InputError(msg)
        return stem, available[stem]
    if identified != [stem] and not force:
        msg = (
            f"advertisement identifies as {', '.join(identified) or 'nothing'}, "
            f"not '{stem}'; pass --force to write anyway"
        )
        raise InputError(msg)
    return stem, available[stem]


def _entry_for(
    target_stem: str,
    advertisement: JsonObject,
    comments: list[JsonValue],
    reason: str | None,
) -> JsonObject:
    """Build the advertisement entry for the target file."""
    if not comments:
        comments = ["captured advertisement"]
    entry: JsonObject = {"advertisement": advertisement}
    if target_stem == "ignore":
        entry["reason"] = reason or _DEFAULT_REASON
    else:
        entry["type"] = target_stem
    entry["_comments"] = comments
    return entry


def _duplicate(
    existing: list[JsonObject], target_stem: str, advertisement: JsonObject, reason: str | None
) -> bool:
    """Return True if an identical advertisement already exists in the file."""
    marker = "reason" if target_stem == "ignore" else "type"
    wanted_type = (reason or _DEFAULT_REASON) if target_stem == "ignore" else target_stem
    for entry in existing:
        if entry.get("advertisement") == advertisement and entry.get(marker) == wanted_type:
            return True
    return False


def _verify_written_entry(path: Path, entry: JsonObject, target_stem: str) -> None:
    """Check the written file loads and contains the new entry."""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        msg = f"written file {path.name} is not valid JSON: {exc}"
        raise InputError(msg) from exc
    if not isinstance(parsed, list) or entry not in cast("list[JsonObject]", parsed):
        msg = "written file does not contain the new entry"
        raise InputError(msg)
    if target_stem == "ignore":
        ignore_advertisements()
    else:
        bms_advertisements(target_stem)


def _load_payload(json_text: str | None, file_text: str | None) -> JsonObject:
    """Load the advertisement JSON from --json text or --file text."""
    if json_text is not None:
        raw = json_text
    elif file_text is not None:
        try:
            raw = Path(file_text).read_text(encoding="utf-8")
        except OSError as exc:
            msg = f"cannot read {file_text}: {exc}"
            raise InputError(msg) from exc
    else:
        msg = "one of --json or --file must be provided"
        raise InputError(msg)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        msg = f"invalid JSON: {exc}"
        raise InputError(msg) from exc
    if not isinstance(payload, dict):
        msg = "advertisement JSON must be an object"
        raise InputError(msg)
    return cast("JsonObject", payload)


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(
        description="Add a captured BLE advertisement to an aiobmsble test data file."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--json", metavar="JSON", help="Advertisement as a JSON string.")
    source.add_argument(
        "--file", metavar="PATH", help="Path to a JSON file with the advertisement."
    )
    parser.add_argument(
        "--target",
        metavar="NAME",
        help="Target test data file stem (e.g. ej_bms) or ignore for ignore.json; "
        "optional when the advertisement identifies as exactly one BMS.",
    )
    parser.add_argument(
        "--reason",
        metavar="WHY",
        help="Reason for ignoring the advertisement (ignore.json target only).",
    )
    parser.add_argument(
        "--comment",
        metavar="TEXT",
        action="append",
        default=[],
        help="Extra comment to store with the entry (repeatable).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Write despite an identification mismatch or a duplicate entry.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the entry that would be added without writing anything.",
    )
    return parser


def _run(args: argparse.Namespace) -> int:
    """Add the advertisement to the target file and report the outcome."""
    json_text = cast("str | None", args.json)
    file_text = cast("str | None", args.file)
    explicit = cast("str | None", args.target)
    reason = cast("str | None", args.reason)
    extra_comments = cast("list[str]", args.comment)
    force = cast("bool", args.force)
    dry_run = cast("bool", args.dry_run)

    payload = _load_payload(json_text, file_text)
    advertisement, entry_comments, address = parse_advertisement(payload)
    comments = _merge_comments(entry_comments, extra_comments)

    identified = _identify_stems(advertisement, address)
    target_stem, target_path = _resolve_target(explicit, identified, force=force)

    if reason is not None and target_stem != "ignore":
        msg = "--reason is only valid for the ignore.json target"
        raise InputError(msg)
    reason_for_entry = reason if target_stem == "ignore" else None
    entry = _entry_for(target_stem, advertisement, comments, reason_for_entry)

    if dry_run:
        sys.stdout.write(json.dumps(entry, indent=2, ensure_ascii=False) + "\n")
        return 0

    original = target_path.read_text(encoding="utf-8")
    try:
        parsed_existing = json.loads(original)
    except json.JSONDecodeError as exc:
        msg = f"{target_path.name} is not valid JSON: {exc}"
        raise InputError(msg) from exc
    if not isinstance(parsed_existing, list):
        msg = f"{target_path.name} must contain a JSON list of objects"
        raise InputError(msg)
    existing = cast("list[JsonObject]", parsed_existing)
    if _duplicate(existing, target_stem, advertisement, reason_for_entry) and not force:
        msg = "an identical advertisement already exists in the target file (use --force)"
        raise InputError(msg)

    existing.append(entry)
    target_path.write_text(
        json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    try:
        _verify_written_entry(target_path, entry, target_stem)
    except Exception:
        target_path.write_text(original, encoding="utf-8")
        raise
    logger.info("Added advertisement to %s (%i entries)", target_path.name, len(existing))
    return 0


def main() -> int:
    """Entry point."""
    args = _build_parser().parse_args()
    logging.basicConfig(format="%(levelname)s: %(message)s", level=logging.INFO)

    try:
        return _run(args)
    except InputError:
        logger.exception("error: cannot add the advertisement")
        return 2


if __name__ == "__main__":
    sys.exit(main())
