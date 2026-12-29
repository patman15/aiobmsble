"""Test the Daly BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from collections.abc import Buffer
from typing import Final, Literal
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str
import pytest

from aiobmsble import BMSConfig, BMSDataError, BMSSample, TempSensor as TS
from aiobmsble.bms.ogt_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import DefGATTChar, MockBleakClient
from tests.test_basebms import BMSBasicTests

_PROTO_DEFS: Final[dict[Literal["A", "B"], dict[int, bytes]]] = {
    "A": {
        0x02: b" U  \x1d\x1a",  # battery_level: 14%
        0x04: b'"  # Q\x1d\x1a',  # cycle_charge: 8.0Ah
        0x08: b"'!R\"\x1d\x1a",  # voltage: 45.681V
        0x0C: b"(% R\x1d\x1a",  # temperature: 21.8°C
        0x10: b"(%VV  \x1d\x1a",  # current: -1.23A
        0x18: b"'(  \x1d\x1a",  # runtime: 7200
        0x2C: b"&#  \x1d\x1a",  # cycles: 99
        0x3C: b"R( R Q\x1d\x1a",  # design_capacity 30Ah
    },
    "B": {
        0x08: b"(% R\x1d\x1a",  # temperature: 21.8°C
        0x09: b"'!R\"\x1d\x1a",  # voltage: 45.681V
        0x0A: b"'R   Q\x1d\x1a",  # current: 1.23A
        0x0D: b" U  \x1d\x1a",  # battery_level: 14%
        0x0F: b'"  # Q\x1d\x1a',  # cycle_charge: 8.0Ah
        0x12: b"VVVV\x1d\x1a",  # runtime: 65536 (inf)
        0x17: b"&#  \x1d\x1a",  # cycles: 99
        0x18: b"R( R Q\x1d\x1a",  # design_capacity 30Ah
        0x3F: b"UQ S\x1d\x1a",  # 3.306V
        0x3E: b"U) S\x1d\x1a",  # 3.300V
        0x3D: b"U( S\x1d\x1a",  # 3.304V
        0x3C: b"U' S\x1d\x1a",  # 3.303V
    },
}

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 45.681,
    "battery_level": 14,
    "cycles": 99,
    "cycle_charge": 8.0,
    "temperatures": [TS(21.75)],
    "cycle_energy": 365.448,
    "design_capacity": 30,
    "power": 56.188,
    "problem": False,
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


# all names result in same encryption key for easier testing


class MockOGTBleakClient(MockBleakClient):
    """Emulate an OGT BMS BleakClient."""

    KEY: Final[int] = 0x10  # key used for decoding, constants are encrypted with this key!
    _proto_defs: Final = _PROTO_DEFS

    def _response(
        self, char_specifier: BleakGATTCharacteristic | int | str | UUID, data: Buffer
    ) -> bytes:
        if isinstance(char_specifier, str) and normalize_uuid_str(
            char_specifier
        ) == normalize_uuid_str("fff6"):
            assert self._ble_device.name is not None
            if self._ble_device.name[9] == "A":
                assert bytes(data)[0:4] == b"\x3b\x42\x51\x51", (
                    "BMS type A command header incorrect."
                )
            else:
                assert bytes(data)[0:4] == b"\x3b\x42\x21\x26", (
                    "BMS type B command header incorrect."
                )

            reg: Final[int] = int(
                bytes((bytes(data)[x] ^ self.KEY) for x in range(4, 6)).decode(encoding="ascii"),
                16,
            )
            assert self._ble_device.name is not None

            if self._ble_device.name[9] == "A" and reg in self._proto_defs["A"]:
                return b";BT<" + bytes(data)[4:6] + self._proto_defs["A"][reg]

            if self._ble_device.name[9] == "B" and reg in self._proto_defs["B"]:
                return b";BT<" + bytes(data)[4:6] + self._proto_defs["B"][reg]

            return b";BT<" + b"Ubb\x7f\x10"  # Error

        return b""

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        assert self._notify_callback is not None
        asyncio.get_running_loop().call_soon(
            self._notify_callback,
            DefGATTChar(1, "fff4"),
            bytearray(self._response(char_specifier, data)),
        )


@pytest.mark.parametrize(
    "ogt_bms_name",
    [
        "SmartBat-A12345",
        "SmartBat-B12294",
    ],
)
async def test_update(patch_bleak_client, ogt_bms_name: str, keep_alive_fixture: bool) -> None:
    """Test OGT BMS data update."""

    patch_bleak_client(MockOGTBleakClient)

    bms = BMS(
        generate_ble_device("cc:cc:cc:cc:cc:cc", ogt_bms_name),
        config=BMSConfig(keep_alive=keep_alive_fixture),
    )

    result: BMSSample = await bms.update()

    # verify all sensors are reported
    if str(ogt_bms_name)[9] == "A":
        assert result == _RESULT_DEFS | {
            "current": -1.23,
            "power": -56.188,
            "battery_charging": False,
            "runtime": 7200,
        }
    else:
        assert result == _RESULT_DEFS | {
            "current": 1.23,
            "delta_cell_voltage": 0.003,
            "power": 56.188,
            "battery_charging": True,
            "cell_count": 4,
            "cell_voltages": [3.306, 3.305, 3.304, 3.303],
        }

    # query again to check already connected state
    result = await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize("count", [0, 4, 16], ids=["none", "4s", "16s"])
async def test_cells(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    count,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test OGT BMS data update for different cell count (16 max)."""

    monkeypatch.setattr(
        MockOGTBleakClient,
        "_proto_defs",
        {
            "A": _PROTO_DEFS["A"],
            "B": {k: v for k, v in _PROTO_DEFS["B"].items() if k < 0x30}
            | {
                key: bytearray(f"U{(chr(0x27), '(', ')', 'Q')[key % 4]} S\x1d\x1a", "ascii")
                for key in range(0x40 - count, 0x40)
            },
        },
    )
    patch_bleak_client(MockOGTBleakClient)

    bms = BMS(
        generate_ble_device("cc:cc:cc:cc:cc:cc", "SmartBat-B12294"),
        config=BMSConfig(keep_alive=False),
    )

    if count:
        assert await bms.update() == _RESULT_DEFS | {
            "current": 1.23,
            "delta_cell_voltage": 0.003,
            "power": 56.188,
            "battery_charging": True,
            "cell_count": count,
            "cell_voltages": [3.306, 3.305, 3.304, 3.303] * (count // 4),
        }
        assert f"cell count: {count}" in caplog.text
    else:
        with pytest.raises(BMSDataError):
            await bms.update()


async def test_device_info(patch_bleak_client) -> None:
    """Test that the BMS returns initialized dynamic device information."""
    patch_bleak_client(MockOGTBleakClient)
    bms = BMS(generate_ble_device(name="SmartBat-B15051"))
    assert await bms.device_info() == {
        "manufacturer": "Offgridtec",
        "model": "LiFePo4 Smart Pro",
        "serial_number": "15051",
    }
    assert bms.name == "SmartBat-B15051"


@pytest.mark.parametrize(
    "wrong_response",
    [
        bytes(7),
        b";AT< )'!R\"\x1d\x1a",
        b";BT< )'!R\"",
        b";BT<#RUN S\x1d\x1a",
        b";BT<Ubb\x7f\x10",
        b"invalid\xf0value",
        b";BT<UQ S\x1d\x1a",
        b";BT< Q!\x1d\x1a",
    ],
    ids=[
        "critical_length",
        "wrong_SOP",
        "wrong_EOP",
        "invalid_character",
        "BMS_error",
        "invalid_value",
        "wrong_reg",
        "odd_length",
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

    def patch_resp(
        _self, char_specifier: BleakGATTCharacteristic | int | str | UUID, _data: Buffer
    ) -> bytearray:
        if isinstance(char_specifier, str) and normalize_uuid_str(
            char_specifier
        ) == normalize_uuid_str("fff6"):
            return bytearray(wrong_response)
        msg = "wrong GATT characteristic"
        raise NotImplementedError(msg)

    monkeypatch.setattr(MockOGTBleakClient, "_response", patch_resp)

    patch_bleak_client(MockOGTBleakClient)

    bms = BMS(generate_ble_device("cc:cc:cc:cc:cc:cc", "SmartBat-B12294"))

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


@pytest.mark.parametrize("local_name", ["SmartBat-C12294", "SmartBat-A"])
async def test_invalid_bms_type(patch_bleak_client, local_name: str) -> None:
    """Test BMS with invalid type 'C'."""

    patch_bleak_client(MockOGTBleakClient)

    bms = BMS(
        generate_ble_device("cc:cc:cc:cc:cc:cc", local_name), config=BMSConfig(keep_alive=True)
    )

    result: BMSSample = await bms.update()
    assert not result
    assert bms._client.is_connected
    await bms.disconnect()
