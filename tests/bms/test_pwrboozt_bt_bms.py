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
    b"\x3a\x30\x31\x35\x34\x30\x31\x30\x30\x45\x43\x30\x30\x30\x31\x30\x32\x30\x33\x30\x34\x30"
    b"\x35\x30\x36\x30\x44\x34\x45\x30\x44\x34\x43\x30\x44\x35\x31\x30\x44\x34\x37\x30\x30\x30"
    b"\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30"
    b"\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30"
    b"\x30\x46\x30\x30\x32\x30\x30\x30\x30\x33\x36\x33\x36\x33\x36\x33\x36\x31\x30\x44\x31\x38"
    b"\x30\x30\x30\x30\x33\x31\x36\x37\x46\x46\x46\x46\x46\x46\x46\x33\x35\x33\x32\x30\x30\x30"
    b"\x41\x30\x34\x30\x30\x30\x33\x36\x33\x30\x30\x30\x31\x39\x41\x32\x38\x30\x30\x30\x31\x41"
    b"\x34\x38\x45\x30\x30\x30\x31\x39\x41\x32\x38\x30\x30\x30\x31\x30\x35\x46\x30\x30\x32\x30"
    b"\x36\x30\x30\x30\x31\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30"
    b"\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30"
    b"\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x46\x30\x00\x7e\x00\x00\x00"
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
            and bytes(data) == b"\x3a\x30\x31\x35\x31\x35\x30\x30\x30\x30\x45\x46\x45\x7e"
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
