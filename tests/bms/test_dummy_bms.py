"""Test the Dummy BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic

from aiobmsble import BMSConfig
from aiobmsble.bms.dummy_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockDummyBleakClient(MockBleakClient):
    """Emulate a Dummy BMS BleakClient."""

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)
        assert self._notify_callback is not None

        self._notify_callback("MockDummyBleakClient", bytearray(f"response to '{data!s}'", "UTF-8"))


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Dummy BMS data update."""

    patch_bleak_client(MockDummyBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == {
        "voltage": 12,
        "current": 1.5,
        "battery_level": 73,
        "battery_charging": True,
        "power": 18,
        "problem": False,
    }

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_device_info(patch_bleak_client) -> None:
    """Test that the BMS returns initialized dynamic device information."""
    patch_bleak_client(MockDummyBleakClient)
    bms = BMS(generate_ble_device())
    assert {"manufacturer", "model"}.issubset(await bms.device_info())
