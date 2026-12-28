"""Test the aiobmsble test data functions.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from bleak.backends.scanner import AdvertisementData
import pytest

from aiobmsble.test_data import _as_json_object, bms_advertisements, ignore_advertisements
from aiobmsble.utils import adv_dict_to_advdata


def test_json_entry_must_be_dictionary() -> None:
    """Reject JSON entries that are not objects."""
    with pytest.raises(TypeError, match="advertisement entry must be a dictionary"):
        _as_json_object(None)


def test_test_data_availability() -> None:
    """That fixtures work, safety measure to avoid package corruption."""
    assert len(bms_advertisements()) > 0
    assert len(ignore_advertisements()) > 0


def test_platform_data_is_anonymized() -> None:
    """Check that platform data MAC addresses keep only the OUI, last three bytes 00."""
    violations: list[str] = [
        f"{sample.bms_type}: {mac}"
        for sample in bms_advertisements()
        for mac in sample.advertisement.platform_data
        if isinstance(mac, str) and not mac.endswith(":00:00:00")
    ]
    violations += [
        f"ignore.json: {mac}"
        for sample in ignore_advertisements()
        for mac in sample.advertisement.platform_data
        if isinstance(mac, str) and not mac.endswith(":00:00:00")
    ]
    assert violations == []


def test_json_dict_to_advdata() -> None:
    """Check that conversion delivers correct types."""

    data = {
        "local_name": "dummy_bms",
        "rssi": -73,
        "manufacturer_data": {"12345": "00112233445566778899AABBCCDDEEFF"},
        "service_data": {"0000262a-0000-1000-8000-00805f9b34fb": "112233445566778899AABB"},
        "service_uuids": ["6e400001-b5a3-f393-e0a9-e50e24dcca9e"],
        "tx_power": 21,
        "platform_data": ("00:11:22:aa:bb:cc", 123, "test", {"check": "ok"}),
    }
    assert adv_dict_to_advdata(data) == AdvertisementData(
        local_name="dummy_bms",
        rssi=-73,
        manufacturer_data={
            12345: b"\x00\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb\xcc\xdd\xee\xff"
        },
        service_data={
            "0000262a-0000-1000-8000-00805f9b34fb": b"\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb"
        },
        service_uuids=["6e400001-b5a3-f393-e0a9-e50e24dcca9e"],
        tx_power=21,
        platform_data=("00:11:22:aa:bb:cc", 123, "test", {"check": "ok"}),
    )
