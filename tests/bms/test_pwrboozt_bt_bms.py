"""Test the PowerBoozt BT-Battery implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS
from aiobmsble.bms.pwrboozt_bt_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

_RESULT_DEFS: Final[BMSSample] = {
    "battery_charging": False,
    "battery_level": 99,
    "current": -0.79,
    "cycles": 3,
    "design_capacity": 105,
    "voltage": 13.618,
    "problem_code": 0,
    "problems": [],
    "heater": False,
    "cell_voltages": [3.406, 3.404, 3.409, 3.399],
    "temperatures": [TS(14.0)] * 4,
    "cell_count": 4,
    "delta_cell_voltage": 0.01,
    "cycle_charge": 103.95,
    "power": -10.758,
    "runtime": 473696,
    "cycle_energy": 1415.591,
    "problem": False,
}

_MSG: Final[bytes] = (
    b":01540100EC000102030405060D4E0D4C0D510D4700000000000000000000000000000000000000000000000"
    b"0F00200003636363610D1800003167FFFFFFF3532000A0400036300019A280001A48E00019A28000105F0020"
    b"600010000000000000000000000000000000000000000000000000000F0\x00~\x00\x00\x00"
)


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockPwrBooztBtBleakClient(MockBleakClient):
    """Emulate a PowerBoozt BT-Battery BleakClient."""

    def _response(
        self, char_specifier: BleakGATTCharacteristic | int | str | UUID, data: Buffer
    ) -> bytes:
        if (
            isinstance(char_specifier, str)
            and normalize_uuid_str(char_specifier) == normalize_uuid_str("fff6")
            and bytes(data) == b":015150000EFE~"
        ):
            return _MSG
        return b""

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)
        assert self._notify_callback is not None
        reply: bytes = self._response(char_specifier, data)
        for offset in range(0, len(reply), 20):
            self._notify_callback(
                "MockPwrBooztBtBleakClient",
                bytearray(reply[offset : offset + 20]),
            )


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test data update through the shared PowerBoozt protocol on fff6."""
    patch_bleak_client(MockPwrBooztBtBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()
