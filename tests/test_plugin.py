"""Test the plugin-author API definitions.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from importlib.metadata import PackageNotFoundError
from typing import TYPE_CHECKING, NoReturn

from hypothesis import given, settings, strategies as st
import pytest

import aiobmsble.plugin
from aiobmsble.plugin import (
    BUG_REPORTS_URL,
    GattDef,
    crc8,
    crc_modbus,
    crc_sum,
    crc_xmodem,
    lrc_modbus,
)

if TYPE_CHECKING:
    from collections.abc import Callable


def test_gattdef_normalizes_services() -> None:
    """Service UUIDs are normalized to the 128-bit lower-case form upon initialization."""
    gatt: GattDef = GattDef(
        services=("FFF0", "1234", "00035b03-58E6-07DD-021A-08123A000300"),
        rx="ffe1",
    )

    assert gatt.services == (
        "0000fff0-0000-1000-8000-00805f9b34fb",
        "00001234-0000-1000-8000-00805f9b34fb",
        "00035b03-58e6-07dd-021a-08123a000300",
    )


def test_gattdef_stores_tuple_type() -> None:
    """Services are stored as a tuple."""
    gatt: GattDef = GattDef(services=("ffe0", "ffe1"), rx="ffe2", tx="ffe2")

    assert isinstance(gatt.services, tuple)


def test_gattdef_rejects_malformed_service() -> None:
    """A malformed service UUID is rejected at initialization."""
    with pytest.raises(ValueError, match="badly formed hexadecimal UUID string"):
        GattDef(services=("not-a-uuid",), rx="ffe1")


def test_crc_calculations() -> None:
    """Check if CRC calculations are correct."""
    # Example data for CRC calculation
    data: bytearray = bytearray([0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39])
    test_fn: list[tuple[Callable[[bytearray], int], int]] = [
        (crc_modbus, 0x4B37),
        (crc8, 0xA1),
        (crc_xmodem, 0x31C3),
        (lrc_modbus, 0xFE23),
        (crc_sum, 0xDD),
    ]

    for crc_fn, expected_crc in test_fn:
        calculated_crc: int = crc_fn(data)
        assert calculated_crc == expected_crc, f"Expected {expected_crc}, got {calculated_crc}"


def _ref_crc_modbus(data: bytes) -> int:
    crc: int = 0xFFFF
    for i in data:
        crc ^= i & 0xFF
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc % 2 else (crc >> 1)
    return crc & 0xFFFF


def _ref_crc_xmodem(data: bytes) -> int:
    crc: int = 0x0000
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1) ^ 0x1021 if (crc & 0x8000) else (crc << 1)
    return crc & 0xFFFF


def _ref_crc8(data: bytes) -> int:
    crc: int = 0x00
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8C if crc & 0x1 else crc >> 1
    return crc & 0xFF


@given(data=st.binary(max_size=256))
@settings(max_examples=10)
def test_crc_library(data: bytes) -> None:
    """Verify the CRC library against the internal reference implementations."""
    assert crc_modbus(data) == _ref_crc_modbus(data)
    assert crc_xmodem(data) == _ref_crc_xmodem(data)
    assert crc8(data) == _ref_crc8(data)
    assert crc_modbus(bytearray(data)) == _ref_crc_modbus(data)


def test_bug_reports_url() -> None:
    """Expose the bug report URL from installed package metadata (pyproject.toml)."""
    assert BUG_REPORTS_URL == "https://github.com/patman15/aiobmsble/issues"
    assert "BUG_REPORTS_URL" in aiobmsble.plugin.__all__


def test_bug_reports_url_missing_metadata(monkeypatch) -> None:
    """Return empty string when the package metadata is missing."""
    def raise_missing(_name) -> NoReturn:
        msg = "aiobmsble"
        raise PackageNotFoundError(msg)

    monkeypatch.setattr(aiobmsble.plugin, "metadata", raise_missing)
    assert aiobmsble.plugin._bug_reports_url() == ""


def test_bug_reports_url_missing_entry(monkeypatch) -> None:
    """Return empty string when no "Bug Reports" entry exists."""
    class FakeMeta:
        def get_all(self, _key) -> list[str]:
            return ["Changelog, https://example.com"]

    monkeypatch.setattr(aiobmsble.plugin, "metadata", lambda _name: FakeMeta())
    assert aiobmsble.plugin._bug_reports_url() == ""
