"""Test advertisements for aiobmsble package.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Generator
from functools import lru_cache
from importlib import resources
import json
from typing import Any, Literal, NamedTuple

from bleak.backends.scanner import AdvertisementData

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


def _parse_adv_from_json(
    entry: dict[str, Any], text_key: Literal["type", "reason"]
) -> tuple[AdvertisementData, str, str, tuple[str, ...]]:
    """Parse a JSON string into an AdvertisementData instance."""
    assert isinstance(entry, dict)
    assert {"advertisement", text_key, "_comments"}.issubset(entry.keys())
    adv: AdvertisementData = adv_dict_to_advdata(entry["advertisement"])
    address: str = adv.platform_data[0] if isinstance(adv.platform_data[0], str) else ""
    bms_type: str = entry[text_key]
    comments: tuple[str, ...] = tuple(entry["_comments"])

    assert isinstance(adv, AdvertisementData)
    assert isinstance(bms_type, str)
    assert isinstance(entry["_comments"], list)
    assert all(isinstance(c, str) for c in comments)

    return (adv, address, bms_type, comments)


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
                raw_data: list[dict[str, Any]] = json.load(f)
                assert isinstance(raw_data, list)

                for entry in raw_data:
                    adv, address, bms_type, comments = _parse_adv_from_json(entry, "type")
                    assert resource.name == f"{bms_type}.json"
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
            raw_data: list[dict[str, Any]] = json.load(f)
            assert isinstance(raw_data, list)

            for entry in raw_data:
                adv, address, reason, comments = _parse_adv_from_json(entry, "reason")
                yield IgnoredAdvSample(adv, address, reason, comments)

    return tuple(generate_entries())
