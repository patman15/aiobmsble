"""Test the Genixgreen BMS implementation (CBT Power VB frame family, version 0xE1).

Frames were recorded from a QDT30WD device (BTSnoop capture, handles 0xFFE4/0xFFE9).

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str
import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS, TSKind
from aiobmsble.bms.genixgreen_bms import BMS
from aiobmsble.plugin import lrc_modbus
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_FRAME_SIZE = 32

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 53.32,
    "current": 0.0,
    "design_capacity": 100,
    "battery_level": 100,
    "battery_health": 100,
    "cycle_charge": 102.26,
    "cycle_energy": 5452.503,
    "cycles": 34,
    "cell_count": 16,
    "cell_voltages": [
        3.331,
        3.333,
        3.333,
        3.332,
        3.334,
        3.332,
        3.333,
        3.332,
        3.332,
        3.334,
        3.334,
        3.334,
        3.332,
        3.331,
        3.331,
        3.332,
    ],
    "delta_cell_voltage": 0.003,
    "temp_count": 6,
    "temperatures": [
        TS(31.0, TSKind.CELL),
        TS(30.0, TSKind.CELL),
        TS(30.0, TSKind.CELL),
        TS(30.0, TSKind.CELL),
        TS(32.0, TSKind.AMBIENT),
        TS(31.0, TSKind.PCB),
    ],
    "power": 0.0,
    "battery_charging": False,
    "problem": False,
}

_DISCHARGE_DEFS: Final[BMSSample] = {
    "voltage": 53.07,
    "current": -2.77,
    "design_capacity": 100,
    "battery_level": 90,
    "battery_health": 100,
    "cycle_charge": 91.65,
    "cycle_energy": 4863.865,
    "cycles": 43,
    "cell_count": 16,
    "cell_voltages": [
        3.318,
        3.316,
        3.317,
        3.317,
        3.317,
        3.317,
        3.318,
        3.318,
        3.317,
        3.316,
        3.317,
        3.317,
        3.318,
        3.316,
        3.317,
        3.317,
    ],
    "delta_cell_voltage": 0.002,
    "temp_count": 6,
    "temperatures": [
        TS(22.0, TSKind.CELL),
        TS(22.0, TSKind.CELL),
        TS(22.0, TSKind.CELL),
        TS(22.0, TSKind.CELL),
        TS(24.0, TSKind.AMBIENT),
        TS(23.0, TSKind.PCB),
    ],
    "power": -147.004,
    "battery_charging": False,
    "runtime": 119111,
    "problem": False,
}

_FRAME_TELEMETRY: Final[bytes] = (
    b"\x7e\x45\x31\x30\x31\x34\x36\x30\x30\x32\x30\x41\x34\x34\x32\x31\x30\x30\x44\x30\x33\x30\x44"
    b"\x30\x35\x30\x44\x30\x35\x30\x44\x30\x34\x30\x44\x30\x36\x30\x44\x30\x34\x30\x44\x30\x35\x30"
    b"\x44\x30\x34\x30\x44\x30\x34\x30\x44\x30\x36\x30\x44\x30\x36\x30\x44\x30\x36\x30\x44\x30\x34"
    b"\x30\x44\x30\x33\x30\x44\x30\x33\x30\x44\x30\x34\x30\x36\x30\x30\x34\x37\x30\x30\x34\x36\x30"
    b"\x30\x34\x36\x30\x30\x34\x36\x30\x30\x34\x38\x30\x30\x34\x37\x30\x30\x30\x30\x31\x34\x44\x34"
    b"\x32\x37\x46\x32\x31\x43\x32\x37\x46\x32\x30\x30\x32\x32\x36\x34\x36\x34\x30\x30\x30\x30\x30"
    b"\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x45\x31\x43\x30\x30\x30\x32\x46\x35\x39\x32"
    b"\x30\x30\x30\x30\x30\x44\x42\x35\x30\x30\x30\x32\x44\x44\x44\x44\x44\x42\x39\x41\x0d"
)
_FRAME_CAPACITY: Final[bytes] = (
    b"\x7e\x45\x31\x30\x31\x34\x36\x30\x30\x38\x31\x35\x32\x34\x37\x30\x31\x31\x30\x30\x30\x35\x30"
    b"\x30\x30\x31\x34\x30\x30\x30\x46\x30\x33\x35\x46\x31\x45\x30\x44\x34\x38\x30\x30\x33\x32\x30"
    b"\x30\x31\x34\x30\x44\x44\x45\x30\x44\x37\x41\x30\x41\x38\x43\x30\x41\x46\x30\x36\x45\x46\x30"
    b"\x36\x41\x34\x30\x35\x35\x46\x30\x35\x39\x31\x30\x35\x46\x32\x38\x35\x46\x35\x41\x35\x46\x35"
    b"\x41\x32\x38\x32\x44\x32\x38\x32\x44\x36\x34\x31\x45\x38\x32\x31\x34\x32\x39\x30\x34\x32\x37"
    b"\x31\x30\x32\x39\x30\x34\x32\x37\x31\x30\x30\x31\x46\x34\x30\x31\x32\x43\x30\x33\x32\x30\x30"
    b"\x45\x34\x32\x30\x30\x36\x34\x30\x44\x37\x41\x30\x41\x32\x38\x30\x30\x43\x38\x30\x41\x38\x43"
    b"\x30\x41\x32\x38\x30\x30\x30\x41\x37\x30\x38\x30\x30\x30\x36\x34\x36\x41\x34\x30\x35\x32\x44"
    b"\x30\x30\x30\x43\x38\x35\x39\x31\x30\x36\x39\x35\x41\x31\x45\x32\x44\x36\x39\x35\x41\x31\x34"
    b"\x32\x44\x36\x45\x35\x41\x31\x34\x31\x45\x39\x42\x35\x41\x30\x41\x31\x34\x32\x41\x46\x38\x32"
    b"\x35\x31\x43\x30\x30\x43\x38\x37\x35\x33\x30\x30\x30\x30\x41\x30\x42\x42\x38\x32\x43\x45\x43"
    b"\x32\x37\x31\x30\x30\x30\x36\x34\x37\x35\x33\x30\x30\x30\x30\x33\x31\x33\x38\x38\x33\x30\x44"
    b"\x34\x30\x30\x36\x34\x45\x41\x36\x30\x30\x30\x30\x33\x32\x45\x45\x30\x30\x31\x30\x42\x42\x38"
    b"\x30\x30\x30\x31\x30\x31\x32\x43\x30\x30\x30\x35\x30\x30\x33\x43\x35\x30\x34\x42\x32\x38\x33"
    b"\x37\x30\x30\x30\x30\x30\x30\x30\x30\x36\x44\x36\x30\x30\x30\x36\x34\x46\x43\x46\x44\x46\x46"
    b"\x46\x46\x46\x46\x46\x46\x42\x35\x32\x45\x0d"
)
_FRAME_DEVICE: Final[bytes] = (
    b"\x7e\x45\x31\x30\x31\x34\x36\x30\x30\x46\x30\x35\x43\x34\x34\x31\x30\x30\x30\x30\x30\x30\x30"
    b"\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30"
    b"\x30\x30\x30\x30\x36\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30"
    b"\x30\x30\x31\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x32\x33\x35\x30\x30\x30\x30\x30\x30"
    b"\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x45\x43\x31\x37\x0d"
)
_FRAME_DISCHARGE: Final[bytes] = (
    b"\x7e\x45\x31\x30\x31\x34\x36\x30\x30\x32\x30\x41\x34\x34\x32\x31\x30\x30\x43\x46\x36\x30\x43"
    b"\x46\x34\x30\x43\x46\x35\x30\x43\x46\x35\x30\x43\x46\x35\x30\x43\x46\x35\x30\x43\x46\x36\x30"
    b"\x43\x46\x36\x30\x43\x46\x35\x30\x43\x46\x34\x30\x43\x46\x35\x30\x43\x46\x35\x30\x43\x46\x36"
    b"\x30\x43\x46\x34\x30\x43\x46\x35\x30\x43\x46\x35\x30\x36\x30\x30\x33\x45\x30\x30\x33\x45\x30"
    b"\x30\x33\x45\x30\x30\x33\x45\x30\x30\x34\x30\x30\x30\x33\x46\x46\x45\x45\x42\x31\x34\x42\x42"
    b"\x32\x33\x43\x44\x31\x43\x32\x37\x46\x32\x30\x30\x32\x42\x35\x41\x36\x34\x30\x30\x30\x30\x30"
    b"\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x30\x31\x31\x46\x39\x30\x30\x30\x33\x43\x35\x32\x35"
    b"\x30\x30\x30\x30\x31\x31\x37\x42\x30\x30\x30\x33\x41\x32\x32\x45\x44\x39\x43\x32\x0d"
)
_FRAME_MODEL: Final[bytes] = (
    b"\x7e\x45\x31\x30\x31\x34\x36\x30\x30\x33\x30\x31\x43\x34\x46\x34\x37\x34\x44\x33\x31\x33\x30"
    b"\x34\x32\x30\x46\x30\x35\x34\x33\x35\x36\x34\x42\x34\x39\x34\x45\x34\x37\x46\x37\x38\x41\x0d"
)


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockGenixgreenBleakClient(MockBleakClient):
    """Emulate a Genixgreen QDT30WD BMS BleakClient."""

    _wr_buffer: bytearray = bytearray()  # collect individual write calls
    RESP: dict[bytes, bytes] = {
        b"~E10046420000FD9A\r": _FRAME_TELEMETRY,
        b"~E1004647E00201FD1D\r": _FRAME_CAPACITY,
        b"~E1004644E00201FD20\r": _FRAME_DEVICE,
        b"~E100464F0000FD86\r": _FRAME_MODEL,
    }

    def _response(
        self, char_specifier: BleakGATTCharacteristic | int | str | UUID, data: Buffer
    ) -> bytes:
        if isinstance(char_specifier, str) and normalize_uuid_str(
            char_specifier
        ) != normalize_uuid_str("ffe9"):
            return b""

        return self.RESP.get(bytes(data), b"")

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)

        if bytes(data).startswith(b"\x7e"):
            self._wr_buffer = bytearray(data)
        else:
            # concatenate write commands (BMS only accepts 20 bytes at once)
            self._wr_buffer.extend(bytes(data))
        if not bytes(data).endswith(b"\x0d"):
            return

        assert self._notify_callback is not None

        resp: bytes = self._response(char_specifier, self._wr_buffer)
        for notify_data in [
            resp[i : i + BT_FRAME_SIZE] for i in range(0, len(resp), BT_FRAME_SIZE)
        ]:
            self._notify_callback("MockGenixgreenBleakClient", bytearray(notify_data))


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Genixgreen BMS data update."""

    patch_bleak_client(MockGenixgreenBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize(
    "wrong_response",
    [
        b"\x7e\xe1\x00\x46\x47",
        bytes(13),
    ],
    ids=["too_short", "critical_length"],
)
async def test_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    wrong_response: bytes,
) -> None:
    """Test data update with BMS returning invalid data."""

    patch_bms_timeout()

    monkeypatch.setattr(
        MockGenixgreenBleakClient,
        "RESP",
        MockGenixgreenBleakClient.RESP | {b"~E10046420000FD9A\r": wrong_response},
    )

    patch_bleak_client(MockGenixgreenBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


def _frame(info: bytes) -> bytes:
    """Wrap an info payload into a Genixgreen response frame with a valid length and LRC."""
    length: Final[int] = len(info) * 2
    text: Final[bytes] = (
        bytes([0xE1, 0x01, 0x46, 0x00]).hex().upper().encode()
        + int.to_bytes(length + (BMS._lencs(length) << 12), 2, "big").hex().upper().encode()
        + info.hex().upper().encode()
    )
    return b"~" + text + f"{lrc_modbus(text):04X}".encode() + b"\r"


async def test_short_telemetry_response(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client
) -> None:
    """Test that a valid but truncated telemetry frame is rejected."""

    info: Final[bytes] = bytes.fromhex(_FRAME_TELEMETRY[1:-5].decode()[12:])
    monkeypatch.setattr(  # checksummed telemetry frame that ends before the data fields
        MockGenixgreenBleakClient,
        "RESP",
        MockGenixgreenBleakClient.RESP | {b"~E10046420000FD9A\r": _frame(info[:40])},
    )
    patch_bleak_client(MockGenixgreenBleakClient)

    bms = BMS(generate_ble_device())

    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        await bms.update()

    await bms.disconnect()


async def test_short_capacity_response(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test that a valid but truncated capacity frame is rejected."""

    info: Final[bytes] = bytes.fromhex(_FRAME_CAPACITY[1:-5].decode()[12:])
    monkeypatch.setattr(  # checksummed capacity frame too short to hold the design capacity
        MockGenixgreenBleakClient,
        "RESP",
        MockGenixgreenBleakClient.RESP | {b"~E1004647E00201FD1D\r": _frame(info[:20])},
    )
    patch_bleak_client(MockGenixgreenBleakClient)

    bms = BMS(generate_ble_device())

    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        await bms.update()

    await bms.disconnect()


async def test_discharge_current_and_temperature(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client
) -> None:
    """Test current scaling (0.01 A, negative while discharging)."""

    monkeypatch.setattr(
        MockGenixgreenBleakClient,
        "RESP",
        MockGenixgreenBleakClient.RESP | {b"~E10046420000FD9A\r": _FRAME_DISCHARGE},
    )
    patch_bleak_client(MockGenixgreenBleakClient)

    bms = BMS(generate_ble_device())
    result: BMSSample = await bms.update()

    assert result == _DISCHARGE_DEFS

    await bms.disconnect()
