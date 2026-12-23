"""Test the Vatrer BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS, TSKind
from aiobmsble.bms.vatrer_bms import BMS
from aiobmsble.exceptions import BMSDataError, BMSTimeoutError
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 52.67,
    "current": -4.96,
    "battery_level": 40,
    "battery_health": 100,
    "cycle_charge": 39.7,
    "cycle_energy": 2090.999,
    "cycles": 27,
    "delta_cell_voltage": 0.003,
    "cell_count": 16,
    "runtime": 28814,
    "temp_count": 4,
    "temperatures": [TS(v) for v in (18.0, 20.0, 19.0, 20.0, 20.0)] + [TS(20.0, TSKind.MOSFET)],
    "battery_charging": False,
    "power": -261.243,
    "balancing_cells": 0,
    "balancer": False,
    "charge_mosfet": True,
    "discharge_mosfet": True,
    "problem": False,
    "cell_voltages": [
        3.295,
        3.295,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.296,
        3.293,
    ],
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockVatrerBleakClient(MockBleakClient):
    """Emulate a Vatrer BMS BleakClient."""

    RESP: dict[bytes, bytes] = {
        b"\x02\x03\x00\x34\x00\x12\x84\x3a": (
            b"\x02\x03\x24\x00\x04\x00\x12\x00\x14\x00\x13\x00\x14\x00\x14\x00\x14\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x34\x02\x40\x00\x00\x00\x00\x46\x43"
        ),  # temp info
        b"\x02\x03\x00\x00\x00\x14\x45\xf6": (
            b"\x02\x03\x28\x14\x93\xff\xff\xfe\x10\x00\x28\x0f\x82\x27\x10\x00\x1b\x00\x64\x00\x01"
            b"\x00\x00\x00\x01\x0c\xe0\x0c\xdd\x00\x03\x00\x0f\x00\x10\x00\x14\x00\x12\x00\x02\x00"
            b"\x04\xe4\xe5"
        ),  # status info
        b"\x02\x03\x00\x15\x00\x1f\x15\xf5": (
            b"\x02\x03\x3e\x00\x10\x0c\xdf\x0c\xdf\x0c\xe0\x0c\xe0\x0c\xe0\x0c\xe0\x0c\xe0\x0c\xe0"
            b"\x0c\xe0\x0c\xe0\x0c\xe0\x0c\xe0\x0c\xe0\x0c\xe0\x0c\xe0\x0c\xdd\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\xcb\x54"
        ),  # cell info
    }

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)
        assert self._notify_callback is not None
        self._notify_callback("MockVatrerBleakClient", bytearray(self.RESP.get(bytes(data), b"")))


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Vatrer BMS data update."""

    patch_bleak_client(MockVatrerBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize(
    "wrong_response",
    [
        b"\x01\x03\x24" + bytes(36) + b"\x7b\xa1",
        b"\x02\x03\x24" + bytes(36) + b"\x60\x15\x00",
        b"\x02\x03\x24" + bytes(36) + b"\x60\x16",
        b"\x02\x03\x21" + bytes(33) + b"\xba\x66",
        b"",
    ],
    ids=[
        "wrong_SOF",
        "wrong_length",
        "wrong_CRC",
        "wrong_type",
        "empty_frame",
    ],
)
async def test_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    wrong_response: bytes,
) -> None:
    """Test data up date with BMS returning invalid data."""

    patch_bms_timeout()

    monkeypatch.setattr(
        MockVatrerBleakClient,
        "RESP",
        MockVatrerBleakClient.RESP | {b"\x02\x03\x00\x34\x00\x12\x84\x3a": wrong_response},
    )

    patch_bleak_client(MockVatrerBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises((BMSDataError, BMSTimeoutError)):
        result = await bms.update()

    assert not result
    await bms.disconnect()


@pytest.mark.parametrize(
    "problem_response",
    [
        (
            b"\x02\x03\x24\x00\x04\x00\x12\x00\x14\x00\x13\x00\x14\x00\x14\x00\x14\x80\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x34\x02\x40\x00\x00\x00\x00\xce\x2b"
        ),
        (
            b"\x02\x03\x24\x00\x04\x00\x12\x00\x14\x00\x13\x00\x14\x00\x14\x00\x14\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x01\x34\x02\x40\x00\x00\x00\x00\x87\x8f"
        ),
    ],
    ids=["first_bit", "last_bit"],
)
async def test_problem_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    problem_response: bytes,
) -> None:
    """Test data update with BMS returning error flags."""

    monkeypatch.setattr(
        MockVatrerBleakClient,
        "RESP",
        MockVatrerBleakClient.RESP | {b"\x02\x03\x00\x34\x00\x12\x84\x3a": problem_response},
    )

    patch_bleak_client(MockVatrerBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = await bms.update()
    assert result == _RESULT_DEFS | {"problem": True}

    await bms.disconnect()
