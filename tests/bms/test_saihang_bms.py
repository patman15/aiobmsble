"""Test the Saihang BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final, override
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS, TSKind
from aiobmsble.bms.saihang_bms import BMS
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

        for notification in self._responses():
            self._notify_callback("MockSaihangBleakClient", bytearray(notification))

    def _responses(self) -> tuple[bytes, ...]:
        """Return the notifications sent as reply to a request."""
        return (self._RESP,)


class MockFragmentedBleakClient(MockSaihangBleakClient):
    """Emulate a Saihang BMS that splits its reply over two notifications."""

    # recorded from a 16 cell Saihang BMS via an ESPHome Bluetooth proxy
    _FRAGMENTS: tuple[bytes, ...] = (
        (
            b"\xa5\xa5\x00\x03\x90\x00\x00\x00\xd9\x00\x00\x14\xbe\x00\x53\x00\x64\x00\x00\x21\x76\x00"
            b"\x00\x28\x3e\x00\x00\x27\x10\x01\x4d\xff\xff\x00\x00\x00\x00\x26\x00\x00\x00\x00\x00\x00"
            b"\x10\x0c\xf7\x0c\xf7\x0c\xf8\x0c\xf7\x0c\xf7\x0c\xf7\x0c\xf8\x0c\xf7\x0c\xf7\x0c\xf6\x0c"
            b"\xf6\x0c\xf7\x0c\xf7\x0c\xf7\x0c\xf7\x0c\xf5\xff\xff\xff\xff\xff\xff\xff\xff\x00\x04\x0b"
            b"\x6a\x0b\x65\x0b\x69"
        ),
        (
            b"\x0b\x67\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x0b\x5f\x0b\x6f\xff\xff\xff\xff"
            b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x00\x00\xdd\xe0\x00\x00\xe1\x00\x00\x00\xd3\x40"
            b"\x00\x0a\x0e\x10\x0e\x42\x0d\x34\x00\x0a\x00\x00\xe4\x0b"
        ),
    )

    @override
    def _responses(self) -> tuple[bytes, ...]:
        return self._FRAGMENTS


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Saihang BMS data update."""

    patch_bleak_client(MockSaihangBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS
    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_fragmented_response(patch_bleak_client) -> None:
    """Test that a reply split over two notifications is reassembled."""

    patch_bleak_client(MockFragmentedBleakClient)

    bms = BMS(generate_ble_device())

    # query twice to verify that no data of the first reply is left over
    for _ in range(2):
        result: BMSSample = await bms.update()
        assert result.get("voltage") == 53.1
        assert result.get("current") == 2.17
        assert result.get("cell_count") == 16
        assert result.get("temperatures") == [
            TS(19.2, TSKind.CELL),
            TS(18.7, TSKind.CELL),
            TS(19.1, TSKind.CELL),
            TS(18.9, TSKind.CELL),
            TS(18.1, TSKind.MOSFET),
            TS(19.7, TSKind.AMBIENT),
        ]

    await bms.disconnect()


@pytest.mark.parametrize(
    "fragments",
    [MockFragmentedBleakClient._FRAGMENTS[:1], MockFragmentedBleakClient._FRAGMENTS[1:]],
    ids=["missing_end", "missing_start"],
)
async def test_incomplete_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    fragments: tuple[bytes, ...],
) -> None:
    """Test that an incomplete reply is discarded and the next complete one is decoded."""

    patch_bms_timeout()
    patch_bleak_client(MockFragmentedBleakClient)
    bms = BMS(generate_ble_device())

    with monkeypatch.context() as ctx:
        ctx.setattr(MockFragmentedBleakClient, "_FRAGMENTS", fragments)
        with pytest.raises(TimeoutError):
            await bms.update()

    assert (await bms.update()).get("voltage") == 53.1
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
