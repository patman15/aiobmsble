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
    b"~E101460020A442100D030D050D050D0"
    b"40D060D040D050D040D040D060D060D0"
    b"60D040D030D030D04060047004600460"
    b"04600480047000014D427F21C27F2002"
    b"2646400000000000000000E1C0002F59"
    b"200000DB50002DDDDDB9A\r"
)
_FRAME_CAPACITY: Final[bytes] = (
    b"~E1014600815247011000500014000F0"
    b"35F1E0D48003200140DDE0D7A0A8C0AF"
    b"06EF06A4055F059105F285F5A5F5A282"
    b"D282D641E8214290427102904271001F"
    b"4012C03200E4200640D7A0A2800C80A8"
    b"C0A28000A708000646A4052D000C8591"
    b"0695A1E2D695A142D6E5A141E9B5A0A1"
    b"42AF8251C00C87530000A0BB82CEC271"
    b"0006475300003138830D40064EA60000"
    b"32EE0010BB80001012C0005003C504B2"
    b"837000000006D600064FCFDFFFFFFFFB"
    b"52E\r"
)
_FRAME_DEVICE: Final[bytes] = (
    b"~E1014600F05C4410000000000000000"
    b"00000000000000000060000000000000"
    b"00000001000000000002350000000000"
    b"000000000EC17\r"
)
_FRAME_DISCHARGE: Final[bytes] = (
    b"~E101460020A442100CF60CF40CF50CF50CF50CF50CF60CF60CF50CF40CF50CF50CF60CF40CF50CF50"
    b"6003E003E003E003E0040003FFEEB14BB23CD1C27F2002B5A64000000000000000011F90003C52500"
    b"00117B0003A22ED9C2\r"
)
_FRAME_MODEL: Final[bytes] = b"~E1014600301C4F474D3130420F0543564B494E47F78A\r"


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
        + int.to_bytes(length + (BMS._lencs(length) << 12), 2, "big")
        .hex()
        .upper()
        .encode()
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


async def test_short_capacity_response(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client
) -> None:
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
