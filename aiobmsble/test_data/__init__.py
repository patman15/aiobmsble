"""Test advertisements for aiobmsble package.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Generator
from functools import lru_cache
from importlib import resources
import json
from typing import Any, Literal, NamedTuple, cast

from bleak.backends.scanner import AdvertisementData

from aiobmsble._validation import raise_if
from aiobmsble.utils import adv_dict_to_advdata

__all__: list[str] = [
    "BMSAdvSample",
    "IgnoredAdvSample",
    "bms_advertisements",
    "ignore_advertisements",
]


class BMSAdvSample(NamedTuple):
    """Recorded advertisement of a supported BMS."""

    advertisement: AdvertisementData
    address: str
    bms_type: str
    """BMS type (plugin module name) that shall identify the advertisement."""
    comments: tuple[str, ...]


class IgnoredAdvSample(NamedTuple):
    """Recorded advertisement that shall not be identified as a BMS."""

    advertisement: AdvertisementData
    address: str
    reason: str
    """Why the advertisement shall not be detected."""
    comments: tuple[str, ...]


def _as_json_object(entry: object) -> dict[str, object]:
    """Validate and type a parsed JSON object."""
    raise_if(isinstance(entry, dict), TypeError, "advertisement entry must be a dictionary")
    return cast("dict[str, object]", entry)


def _parse_adv_from_json(
    entry: dict[str, object], text_key: Literal["type", "reason"]
) -> tuple[AdvertisementData, str, str, tuple[str, ...]]:
    """Parse a JSON string into an AdvertisementData instance."""
    raise_if(
        {"advertisement", text_key, "_comments"}.issubset(entry),
        ValueError,
        f"advertisement entry must contain advertisement, {text_key}, and _comments",
    )
    advertisement: dict[str, object] = _as_json_object(entry["advertisement"])
    adv: AdvertisementData = adv_dict_to_advdata(cast("dict[str, Any]", advertisement))
    address: str = adv.platform_data[0] if isinstance(adv.platform_data[0], str) else ""
    bms_type: object = entry[text_key]
    raise_if(isinstance(bms_type, str), TypeError, f"{text_key} must be a string")
    bms_type = cast("str", bms_type)
    raw_comments: object = entry["_comments"]
    raise_if(isinstance(raw_comments, list), TypeError, "_comments must be a list")
    raw_comments = cast("list[object]", raw_comments)
    comments: tuple[object, ...] = tuple(raw_comments)
    raise_if(
        all(isinstance(comment, str) for comment in comments),
        TypeError,
        "all _comments entries must be strings",
    )

    return (adv, address, bms_type, cast("tuple[str, ...]", comments))


@lru_cache(maxsize=32, typed=True)
def bms_advertisements(bms_filter: str | None = None) -> tuple[BMSAdvSample, ...]:
    """Provide all available BMS advertisements from test data directory.

    Load *_bms.json files from the packaged test data directory.
    If no filter is given, all available advertisements (any type) will be returned.

    Args:
        bms_filter: BMS type whose JSON file name must match exactly, e.g. `jbd_bms`
            for `jbd_bms.json`.

    Returns:
        tuple[BMSAdvSample, ...]: Named tuples with advertisement, address, bms_type,
        and a tuple of comments.

    """

    def generate_entries() -> Generator[BMSAdvSample, Any, None]:
        for resource in resources.files(__package__).iterdir():
            if bms_filter and resource.name != f"{bms_filter}.json":
                continue
            if not resource.name.endswith("_bms.json"):
                continue
            with resource.open("r", encoding="UTF-8") as f:
                raw_data: object = json.load(f)
                raise_if(
                    isinstance(raw_data, list),
                    TypeError,
                    f"{resource.name} must contain a JSON list",
                )
                raw_data = cast("list[object]", raw_data)

                for raw_entry in raw_data:
                    entry: dict[str, object] = _as_json_object(raw_entry)
                    adv, address, bms_type, comments = _parse_adv_from_json(entry, "type")
                    raise_if(
                        resource.name == f"{bms_type}.json",
                        ValueError,
                        f"resource name {resource.name} does not match BMS type {bms_type}",
                    )
                    yield BMSAdvSample(adv, address, bms_type, comments)

    return tuple(generate_entries())


def ignore_advertisements() -> tuple[IgnoredAdvSample, ...]:
    """Provide a tuple of advertisements that shall not be identified as a valid BMS.

    Load the ignore.json file from the packaged test data directory.

    Returns:
        tuple[IgnoredAdvSample, ...]: named tuples with advertisement, MAC address, reason
        why not to detect, and a tuple of comments

    """

    def generate_entries() -> Generator[IgnoredAdvSample, Any, None]:
        with resources.files(__package__).joinpath("ignore.json").open("r", encoding="UTF-8") as f:
            raw_data: object = json.load(f)
            raise_if(isinstance(raw_data, list), TypeError, "ignore.json must contain a JSON list")
            raw_data = cast("list[object]", raw_data)

            for raw_entry in raw_data:
                entry: dict[str, object] = _as_json_object(raw_entry)
                adv, address, reason, comments = _parse_adv_from_json(entry, "reason")
                yield IgnoredAdvSample(adv, address, reason, comments)

    return tuple(generate_entries())
