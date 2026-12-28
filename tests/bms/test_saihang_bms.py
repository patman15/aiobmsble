"""Test the Saihang BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from aiobmsble import BMSConfig, BMSSample, Limit, TempSensor as TS, Threshold, TSKind
from aiobmsble.bms.saihang_bms import BMS
from aiobmsble.exceptions import BMSDataError
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 27.28,
    "battery_charging": False,
    "battery_health": 100,
    "battery_level": 96,
    "cell_count": 8,
    "current": 0.0,
    "cycles": 2,
    "temp_count": 4,
    "temperatures": [
        TS(15.3, TSKind.CELL),
        TS(15.6, TSKind.CELL),
        TS(17.2, TSKind.MOSFET),
        TS(25.0, TSKind.AMBIENT),
    ],
    "cell_voltages": [
        3.497,
        3.434,
        3.368,
        3.389,
        3.372,
        3.435,
        3.405,
        3.384,
    ],
    "cycle_energy": 2629.246,
    "cycle_charge": 96.38,
    "delta_cell_voltage": 0.129,
    "design_capacity": 100,
    "balancing_cells": 0,
    "balancer": False,
    "charge_mosfet": True,
    "discharge_mosfet": True,
    "problem": False,
    "problem_code": 0,
    "power": 0.0,
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockSaihangBleakClient(MockBleakClient):
    """Emulate a Saihang BMS BleakClient."""

    _RESP: Final[bytes] = (
        b"\xa5\xa5\x00\x03\x90\x00\x00\x00\x00\x00\x00\x0a\xa8\x00\x60\x00\x64\x00\x00\x25\xa6\x00"
        b"\x00\x27\x10\x00\x00\x27\x10\x00\x02\xff\xff\x00\x01\x00\x00\x06\x00\x00\x00\x00\x00\x00"
        b"\x08\x0d\xa9\x0d\x6a\x0d\x28\x0d\x3d\x0d\x2c\x0d\x6b\x0d\x4d\x0d\x38\xff\xff\xff\xff\xff"
        b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x00\x02\x0b"
        b"\x43\x0b\x46\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x0b\x56\x0b"
        b"\xa4\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x00\x00\x6d\x60\x00\x00\x72"
        b"\x10\x00\x00\x68\x10\x00\x0a\x0d\xac\x0e\x42\x0d\x02\x00\x0a\x00\x00\x9a\x5a"
    )

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""

        await super().write_gatt_char(char_specifier, data, response)

        if bytes(data) != b"\xa5\xa5\x00\x03\x00\x00\x00\x48\x44\x2d":
            return

        assert self._notify_callback, "write to characteristics but notification not enabled"

        self._notify_callback("MockRoyPowBleakClient", bytearray(self._RESP))


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Saihang BMS data update."""

    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS
    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_limits(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test decoding of the overvoltage protection thresholds."""

    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.limits() == {
        Limit.PACK_OVP: Threshold(trip=29.2, release=26.64, delay=1.0),
        Limit.CELL_OVP: Threshold(trip=3.65, release=3.33, delay=1.0),
    }
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_limits_truncated(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
) -> None:
    """Test that a valid but truncated reply without the threshold block raises an error."""

    # valid frame (SOF, length and CRC correct), but shorter than the threshold block
    short: bytes = b"\xa5\xa5\x01\x03\x10" + bytes(16) + b"\xe4\x59"
    monkeypatch.setattr(MockSaihangBleakClient, "_RESP", short)
    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device())
    with pytest.raises(BMSDataError):
        await bms.limits()
    await bms.disconnect()


def test_gatt_tx_not_used() -> None:
    """Test that TX UUID is intentionally not used."""
    assert BMS.GATT.tx == "fffb"


@pytest.mark.parametrize(
    ("wrong_response"),
    [
        b"",
        b"\xa5\xa5\x00\x03\x90\x71\x5c",
        b"\xa5\xa6" + MockSaihangBleakClient._RESP[2:],
        MockSaihangBleakClient._RESP[:-2] + b"\x00\x00",
        b"\xa5\xa5\x00\x03\x89" + MockSaihangBleakClient._RESP[5:-2] + b"\xfc\x79",
    ],
    ids=[
        "empty",
        "minimal",
        "wrong_SOF",
        "wrong_CRC",
        "wrong_length",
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
    monkeypatch.setattr(MockSaihangBleakClient, "_RESP", wrong_response)
    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()
