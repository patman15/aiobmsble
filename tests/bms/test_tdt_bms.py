"""Test the TDT implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from copy import deepcopy
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.exc import BleakCharacteristicNotFoundError, BleakDeviceNotFoundError
from bleak.uuids import normalize_uuid_str
import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS, TSKind
from aiobmsble.bms.tdt_bms import BMS
from aiobmsble.exceptions import BMSConnectionError
from aiobmsble.plugin import crc_modbus
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_FRAME_SIZE = 27

_PROTO_DEFS: Final[dict[str, dict[int, bytes]]] = {
    "4S4Tv0.0": {
        0x8C: (  # 4 cell message
            b"\x7e\x00\x01\x03\x00\x8c\x00\x20\x04\x0c\xe1\x0c\xdf\x0c\xe1\x0c\xdc\x04\x0b\x93\x0b"
            b"\x9b\x0b\x8d\x0b\x8c\x40\x00\x05\x26\x02\x3f\x04\x1c\x00\x08\x03\xe8\x00\x37\x91\x91"
            b"\x0d"
        ),
        0x8D: (
            b"\x7e\x00\x41\x03\x00\x8d\x00\x18\x04\x00\x00\x00\x00\x04\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x06\x09\x00\x00\x18\x00\x00\x00\xdf\x68\x0d"
        ),
        0x95: (
            b"\x0e\x2c\x00\x03\xa1\xde\x06\x0a\x03\x20\x3d\x31\x00\x7d\xdf\xc5\xa5\x6f\x9b\x9a\xaf"
            b"\x0e\x19\x15\x00\x04\x00\x12\x14\x00\x7e\x00\x01\x06\x00\x95\x00\x07\x07\xe8\x0b\x16"
            b"\x0e\x07\x08\xc9\x41\x0d\x79\xf7\x25"
        ),
    },
    "4S4Tv0.1": {
        0x8C: (  # 4 cell message
            b"\x7e\x01\x01\x03\x00\x8c\x00\x20\x04\x0c\xcc\x0c\xca\x0c\xca\x0c\xc5\x04\x0b\x15\x0b"
            b"\x18\x0b\x16\x0b\x15\x40\x00\x05\x1d\x07\xf8\x0d\x88\x00\x0e\x0d\x48\x00\x3b\xab\xe6"
            b"\x0d"
        ),
        0x8D: (
            b"\x7e\x01\x01\x03\x00\x8d\x00\x18\x04\x00\x00\x00\x00\x04\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x07\x00\x00\x18\x00\x00\x00\xf5\xe6\x0d"
        ),
        0x92: (
            b"\x7e\x01\x01\x03\x00\x92\x00\x3c\x36\x30\x35\x36\x5f\x32\x30\x30\x30\x34\x53\x53\x37"
            b"\x31\x5f\x4c\x34\x34\x36\x00\x47\x6f\x6b\x77\x68\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x30\x31\x32\x33\x34\x35\x36\x37\x38\x39\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\xa4\x2e\x0d"
        ),
    },
    "16S6Tv0.0": {
        0x8C: (  # 16 cell message
            b"\x7e\x00\x01\x03\x00\x8c\x00\x3c\x10\x0c\xe3\x0c\xe6\x0c\xde\x0c\xde\x0c\xdd\x0c"
            b"\xde\x0c\xdd\x0c\xdc\x0c\xdc\x0c\xda\x0c\xde\x0c\xde\x0c\xde\x0c\xdd\x0c\xdf\x0c"
            b"\xde\x06\x0b\x5e\x0b\x6f\x0b\x5e\x0b\x5e\x0b\x5e\x0b\x66\xc0\x39\x14\x96\x03\xdf"
            b"\x04\x3b\x00\x08\x03\xe8\x00\x5b\x2b\x9c\x0d"
        ),
        0x8D: (
            b"\x7e\x00\x01\x03\x00\x8d\x00\x27\x10\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x06\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x00\x0e\x01"
            b"\x00\x00\x18\x00\x00\x00\x00\x0b\x7b\x0d"
        ),
        0x92: (
            b"\x7e\x00\x01\x03\x00\x92\x00\x3c\x36\x30\x33\x32\x5f\x31\x30\x30\x31\x36\x53\x30"
            b"\x30\x30\x5f\x4c\x5f\x34\x31\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x36\x30\x33\x32\x36\x30\x31\x36\x32\x30\x37\x32"
            b"\x37\x30\x30\x30\x31\x00\x00\x00\x50\x01\x0d"
        ),
    },
    "16S6Tv0.4": {  # version 0.4
        0x8C: (  # 16 cell message
            b"\x7e\x04\x01\x03\x00\x8c\x00\x3c\x10\x0c\xb2\x0c\xb8\x0c\xb5\x0c\xb8\x0c\xb4\x0c"
            b"\xb6\x0c\xb8\x0c\xb9\x0c\xb5\x0c\xb9\x0c\xb9\x0c\xb9\x0c\xba\x0c\xb7\x0c\xb7\x0c"
            b"\xb8\x06\x0b\xa9\x0b\xa6\x0b\xb8\x0b\xae\x0b\xc2\x0b\xbb\xc0\xa2\x14\x60\x02\x85"
            b"\x04\xfa\x00\xd5\x04\xb0\x00\x33\x2f\xb4\x0d"
        ),
        0x8D: (
            b"\x7e\x04\x01\x03\x00\x8d\x00\x27\x10\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x06\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x00\x0e\xfe"
            b"\x00\x00\x00\x00\x00\x00\x00\x3f\x56\x0d"
        ),
    },
    "16S6Tv1.1": {
        0x8C: (
            b"\x7e\x00\x01\x03\x00\x8c\x00\x3c\x10\x0c\xf5\x0c\xf2\x0c\xf3\x0c\xf3\x0c\xf0\x0c"
            b"\xf4\x0c\xf2\x0c\xf0\x0c\xf2\x0c\xf3\x0c\xf2\x0c\xf1\x0c\xf1\x0c\xf1\x0c\xf2\x0c"
            b"\xef\x06\x0b\xb8\x0b\xcc\x0b\xae\x0b\xae\x0b\xae\x0b\xae\x00\x05\x14\xb7\x00\x31"
            b"\x00\x63\x00\x0c\x00\x64\x00\x32\x13\x62\x0d"
        ),
        0x8D: (  # device sends wrong CRC with this message
            b"\x7e\x00\x01\x03\x00\x8d\x00\x31\x10\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x06\x00\x00\xf1\xf1\xf1\xf1\x00\x00\x00\x01\x00\x00\x06\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\xd5\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x52\x0d"
        ),
        0x92: (
            b"\x7e\x00\x01\x03\x00\x92\x00\x3c\x31\x2e\x31\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x34\x30\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x30\x30\x30\x31\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x12\x5a\x0d"
        ),
    },
    "16S6Tv1.3": {
        0x8C: (
            b"\x7e\x00\x01\x03\x00\x8c\x00\x3c\x10\x0c\xf4\x0c\xf4\x0c\xf4\x0c\xf4\x0c\xf3\x0c\xf2"
            b"\x0c\xf5\x0c\xf3\x0c\xf3\x0c\xf4\x0c\xf3\x0c\xf2\x0c\xf5\x0c\xf4\x0c\xf3\x0c\xf5\x06"
            b"\x0b\xea\x0b\xfe\x0b\xcc\x0b\xcc\x0b\xcc\x0b\xcc\x40\x00\x14\xba\x00\x19\x00\x32\x00"
            b"\x01\x00\x32\x00\x32\xa3\xbd\x0d"
        ),
        0x8D: (
            b"\x7e\x00\x01\x03\x00\x8d\x00\x31\x10\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x06\x00\x00\xf1\xf1\xf1\xf1\x00\x00\x00\x00\x00\x00\x06\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x19\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x82\x0d"
        ),  # device sends wrong CRC with this message
        0x92: (
            b"\x7e\x00\x01\x03\x00\x92\x00\x3c\x43\x4c\x59\x2d\x35\x36\x37\x33\x2d\x56\x31\x2e\x33"
            b"\x00\x00\x00\x00\x00\x00\x00\x32\x32\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x30\x30\x30\x31\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x05\x19\x0d"
        ),
    },
}


_RESULT_DEFS: dict[str, BMSSample] = {
    "4S4Tv0.0": {
        "cell_count": 4,
        "temp_count": 4,
        "voltage": 13.18,
        "current": 0.0,
        "battery_level": 55,
        "cycle_charge": 57.5,
        "full_charge": 105.2,
        "battery_health": 100.0,
        "cycles": 8,
        "design_capacity": 100,
        "cycle_energy": 757.85,
        "power": 0.0,
        "battery_charging": False,
        "cell_voltages": [3.297, 3.295, 3.297, 3.292],
        "temperatures": [
            TS(23.3, TSKind.AMBIENT),
            TS(24.1, TSKind.MOSFET),
            TS(22.7, TSKind.CELL),
            TS(22.6, TSKind.CELL),
        ],
        "delta_cell_voltage": 0.005,
        "charge_mosfet": True,
        "discharge_mosfet": True,
        "problem": False,
        "problem_code": 0,
    },
    "4S4Tv0.1": {
        "cell_count": 4,
        "temp_count": 4,
        "voltage": 13.09,
        "current": 0.0,
        "battery_level": 59,
        "cycle_charge": 204.0,
        "full_charge": 346.4,
        "battery_health": 100.0,
        "cycles": 14,
        "design_capacity": 340,
        "cycle_energy": 2670.36,
        "power": 0.0,
        "battery_charging": False,
        "cell_voltages": [3.276, 3.274, 3.274, 3.269],
        "temperatures": [
            TS(10.7, TSKind.AMBIENT),
            TS(11.0, TSKind.MOSFET),
            TS(10.8, TSKind.CELL),
            TS(10.7, TSKind.CELL),
        ],
        "delta_cell_voltage": 0.007,
        "charge_mosfet": False,
        "discharge_mosfet": False,
        "problem": False,
        "problem_code": 0,
    },
    "16S6Tv0.0": {
        "cell_count": 16,
        "temp_count": 6,
        "voltage": 52.7,
        "current": -5.7,
        "battery_level": 91,
        "cycle_charge": 99.1,
        "full_charge": 108.3,
        "battery_health": 100.0,
        "cycles": 8,
        "design_capacity": 100,
        "cycle_energy": 5222.57,
        "power": -300.39,
        "battery_charging": False,
        "cell_voltages": [
            3.299,
            3.302,
            3.294,
            3.294,
            3.293,
            3.294,
            3.293,
            3.292,
            3.292,
            3.290,
            3.294,
            3.294,
            3.294,
            3.293,
            3.295,
            3.294,
        ],
        "temperatures": [TS(18.0, TSKind.AMBIENT), TS(19.7, TSKind.MOSFET)]
        + [TS(v, TSKind.CELL) for v in (18.0, 18.0, 18.0, 18.8)],
        "delta_cell_voltage": 0.012,
        "runtime": 62589,
        "charge_mosfet": True,
        "discharge_mosfet": True,
        "problem": False,
        "problem_code": 0,
    },
    "16S6Tv0.4": {
        "cell_count": 16,
        "temp_count": 6,
        "cell_voltages": [
            3.25,
            3.256,
            3.253,
            3.256,
            3.252,
            3.254,
            3.256,
            3.257,
            3.253,
            3.257,
            3.257,
            3.257,
            3.258,
            3.255,
            3.255,
            3.256,
        ],
        "temperatures": [TS(25.5, TSKind.AMBIENT), TS(25.2, TSKind.MOSFET)]
        + [TS(v, TSKind.CELL) for v in (27.0, 26.0, 28.0, 27.3)],
        "voltage": 52.16,
        "current": -16.2,
        "cycle_charge": 64.5,
        "full_charge": 127.4,
        "battery_health": 100.0,
        "battery_level": 51,
        "cycles": 213,
        "design_capacity": 120,
        "problem_code": 0,
        "delta_cell_voltage": 0.008,
        "cycle_energy": 3364.32,
        "power": -844.992,
        "battery_charging": False,
        "runtime": 14333,
        "charge_mosfet": True,
        "discharge_mosfet": True,
        "problem": False,
    },
    "16S6Tv1.1": {
        "cell_count": 16,
        "temp_count": 6,
        "cell_voltages": [
            3.317,
            3.314,
            3.315,
            3.315,
            3.312,
            3.316,
            3.314,
            3.312,
            3.314,
            3.315,
            3.314,
            3.313,
            3.313,
            3.313,
            3.314,
            3.311,
        ],
        "temperatures": [
            TS(27.0, TSKind.AMBIENT),
            TS(29.0, TSKind.MOSFET),
            TS(26.0, TSKind.CELL),
            TS(26.0, TSKind.CELL),
            TS(26.0, TSKind.CELL),
            TS(26.0, TSKind.CELL),
        ],
        "voltage": 53.03,
        "current": 5,
        "cycle_charge": 49,
        "full_charge": 99,
        "battery_health": 99.0,
        "design_capacity": 100,
        "battery_level": 50,
        "cycles": 12,
        "problem_code": 0,
        "charge_mosfet": True,
        "discharge_mosfet": True,
        "delta_cell_voltage": 0.006,
        "cycle_energy": 2598.47,
        "power": 265.15,
        "battery_charging": True,
        "problem": False,
    },
    "16S6Tv1.3": {
        "cell_count": 16,
        "temp_count": 6,
        "cell_voltages": [
            3.316,
            3.316,
            3.316,
            3.316,
            3.315,
            3.314,
            3.317,
            3.315,
            3.315,
            3.316,
            3.315,
            3.314,
            3.317,
            3.316,
            3.315,
            3.317,
        ],
        "temperatures": [
            TS(32.0, TSKind.AMBIENT),
            TS(34.0, TSKind.MOSFET),
            TS(29.0, TSKind.CELL),
            TS(29.0, TSKind.CELL),
            TS(29.0, TSKind.CELL),
            TS(29.0, TSKind.CELL),
        ],
        "voltage": 53.06,
        "current": 0.0,
        "cycle_charge": 25,
        "full_charge": 50,
        "battery_health": 100.0,
        "design_capacity": 50,
        "battery_level": 50,
        "cycles": 1,
        "problem_code": 0,
        "charge_mosfet": True,
        "discharge_mosfet": True,
        "battery_charging": False,
        "delta_cell_voltage": 0.003,
        "cycle_energy": 1326.5,
        "power": 0.0,
        "problem": False,
    },
}


@pytest.fixture(name="protocol_type", params=_PROTO_DEFS.keys())
def proto(request: pytest.FixtureRequest) -> str:
    """Protocol fixture."""
    assert isinstance(request.param, str)
    return request.param


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockTDTBleakClient(MockBleakClient):
    """Emulate a TDT BMS BleakClient."""

    HEAD_CMD: Final[int] = 0x7E
    TAIL_CMD: Final[int] = 0x0D
    CMDS: Final[dict[int, bytes]] = {
        0x8C: b"\x00\x01\x03\x00\x8c\x00\x00",
        0x8D: b"\x00\x01\x03\x00\x8d\x00\x00",
        0x92: b"\x00\x01\x03\x00\x92\x00\x00",
    }
    RESP: Final[dict[int, bytes]] = deepcopy(_PROTO_DEFS["16S6Tv0.0"])

    _char_fffa: int = 0x0  # return value for UUID "fffa"

    def _response(
        self, char_specifier: BleakGATTCharacteristic | int | str | UUID, data: Buffer
    ) -> bytes:
        if (
            isinstance(char_specifier, str)
            and normalize_uuid_str(char_specifier) == normalize_uuid_str("fff2")
            and bytes(data)[0] == self.HEAD_CMD
            and bytes(data)[-1] == self.TAIL_CMD
        ):
            for k, v in self.CMDS.items():
                if bytes(data)[1:].startswith(v) and (k in self.RESP):
                    return self.RESP[k]

        return b""

    def _handle_auth_char(self, char_specifier, data) -> bool:
        if isinstance(char_specifier, str) and normalize_uuid_str(
            char_specifier
        ) == normalize_uuid_str("fffa"):
            if data == b"HiLink":
                self._char_fffa = 0x1
            return True
        return False

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data)

        if self._handle_auth_char(char_specifier, data):
            return

        assert self._notify_callback, "write to characteristics but notification not enabled"

        resp: bytes = self._response(char_specifier, data)
        for notify_data in [
            resp[i : i + BT_FRAME_SIZE] for i in range(0, len(resp), BT_FRAME_SIZE)
        ]:
            self._notify_callback("MockTDTBleakClient", bytearray(notify_data))

    async def read_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        **kwargs,
    ) -> bytearray:
        """Mock read GATT characteristics."""

        if isinstance(char_specifier, str) and normalize_uuid_str(char_specifier)[4:8] == "fffa":
            return bytearray(int.to_bytes(self._char_fffa, 1, "big"))

        return await super().read_gatt_char(char_specifier, kwargs=kwargs)


async def test_update(
    monkeypatch: pytest.MonkeyPatch,
    patch_bms_timeout,
    patch_bleak_client,
    protocol_type: str,
    keep_alive_fixture: bool,
) -> None:
    """Test TDT BMS data update."""

    patch_bms_timeout()  # required for header detection
    monkeypatch.setattr(MockTDTBleakClient, "RESP", _PROTO_DEFS[protocol_type])
    patch_bleak_client(MockTDTBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS[protocol_type]

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_update_wo_auth(
    monkeypatch: pytest.MonkeyPatch,
    patch_bms_timeout,
    patch_bleak_client,
) -> None:
    """Test TDT BMS data update."""

    def _unavail_auth_char(self, char_specifier, data) -> bool:
        if isinstance(char_specifier, str) and normalize_uuid_str(
            char_specifier
        ) == normalize_uuid_str("fffa"):
            msg = "MockTDTBleakClient"
            raise BleakCharacteristicNotFoundError(msg)
        return False

    patch_bms_timeout()
    monkeypatch.setattr(MockTDTBleakClient, "_handle_auth_char", _unavail_auth_char)
    monkeypatch.setattr(MockTDTBleakClient, "RESP", _PROTO_DEFS["4S4Tv0.0"])
    patch_bleak_client(MockTDTBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig())

    assert await bms.update() == _RESULT_DEFS["4S4Tv0.0"]

    await bms.disconnect()


async def test_update_0x1e_head(
    monkeypatch: pytest.MonkeyPatch,
    patch_bms_timeout,
    patch_bleak_client,
    keep_alive_fixture: bool,
) -> None:
    """Test TDT BMS data update."""

    resp_0x1e: Final[dict[int, bytes]] = {
        0x8C: (  # 4 cell message
            b"\x7e\x00\x01\x03\x00\x8c\x00\x20\x04\x0c\xe1\x0c\xdf\x0c\xe1\x0c"
            b"\xdc\x04\x0b\x93\x0b\x9b\x0b\x8d\x0b\x8c\x40\x00\x05\x26\x02\x3f"
            b"\x04\x1c\x00\x08\x03\xe8\x00\x37\x91\x91\x0d"
        ),
        0x8D: (  # independent of the query, reply header is always 0x7E
            b"\x7e\x00\x41\x03\x00\x8d\x00\x18\x04\x00\x00\x00\x00\x04\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x06\x09\x00\x00\x18\x00\x00\x00"
            b"\xdf\x68\x0d"
        ),
    }

    patch_bms_timeout()
    monkeypatch.setattr(MockTDTBleakClient, "HEAD_CMD", 0x1E)
    monkeypatch.setattr(MockTDTBleakClient, "RESP", resp_0x1e)
    patch_bleak_client(MockTDTBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS["4S4Tv0.0"]

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize(("header"), [0x7E, 0x1E], ids=["7e", "1e"])
async def test_device_info(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    protocol_type: str,
    header: int,
) -> None:
    """Test that the BMS returns initialized dynamic device information."""
    monkeypatch.setattr(MockTDTBleakClient, "RESP", _PROTO_DEFS[protocol_type])
    monkeypatch.setattr(MockTDTBleakClient, "HEAD_CMD", header)
    patch_bms_timeout()
    patch_bleak_client(MockTDTBleakClient)
    bms = BMS(generate_ble_device())
    assert await bms.device_info() == MockBleakClient.default_info | (
        {}
        if protocol_type in ("4S4Tv0.0", "16S6Tv0.4")
        else (
            {
                "sw_version": "6056_20004SS71_L446",
                "manufacturer": "Gokwh",
                "serial_number": "0123456789",
            }
            if protocol_type == "4S4Tv0.1"
            else {
                "sw_version": "6032_10016S000_L_41",
                "manufacturer": "",
                "serial_number": "60326016207270001",
            }
            if protocol_type == "16S6Tv0.0"
            else (
                {
                    "sw_version": "CLY-5673-V1.3",
                    "manufacturer": "22",
                    "serial_number": "0001",
                }
                if protocol_type == "16S6Tv1.3"
                else {
                    "sw_version": "1.1",
                    "manufacturer": "40",
                    "serial_number": "0001",
                }
            )
        )
    )


@pytest.mark.parametrize(
    "wrong_response",
    [
        b"\x7e\x00\x01\x03\x00\x8c\x00\x01\x00\xa1\x18\x00",
        b"\x7e\x10\x01\x03\x00\x8c\x00\x01\x00\xad\x19\x0d",
        b"\x7e\x00\x01\x03\x00\x8c\x00\x01\x00\xa1\x00\x0d",
        b"\x7e\x00\x01\x03\x00\x92\x00\x01\x00\x89\x1e\x0d",
        b"\x7e\x00\x01\x03\x00\x8c\x00\x01\x00\xa1\x18\x0d\x00",
        b"\x7e\x00\x01\x03\x00\x8c\x00\x01\x00\xa1\x0d",
        b"\x7e\x00\x01\x03\x01\x8c\x00\x01\x00\x61\x25\x0d",
    ],
    ids=[
        "invalid frame end",
        "invalid version",
        "invalid CRC",
        "invalid type",
        "oversized frame",
        "undersized frame",
        "error response",
    ],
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
        MockTDTBleakClient, "RESP", MockTDTBleakClient.RESP | {0x8C: wrong_response}
    )

    patch_bleak_client(MockTDTBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


async def test_incorrect_crc(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
) -> None:
    """Test BMS returning invalid CRC on 0x8D frame, while expected to be correct."""

    patch_bms_timeout()
    monkeypatch.setattr(
        MockTDTBleakClient,
        "RESP",
        MockTDTBleakClient.RESP
        | {
            0x8D: b"\x7e\x04\x01\x03\x00\x8d\x00\x27\x10\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x06\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x00\x0e"
            b"\xfe\x00\x00\x00\x00\x00\x00\x00\x3f\xff\x0d"
        },
    )

    patch_bleak_client(MockTDTBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


def _truncate_frame(frame: bytes, length: int) -> bytes:
    """Return a valid frame with the payload truncated to the given length."""
    body: bytearray = bytearray(frame[: 8 + length])
    body[6:8] = length.to_bytes(2, "big")
    return bytes(body) + crc_modbus(body).to_bytes(2, "big") + b"\x0d"


@pytest.mark.parametrize(
    ("cmd", "length"),
    [(0x8C, 0), (0x8C, 33), (0x8D, 22)],
    ids=["no_cells", "short_cells", "short_status"],
)
async def test_short_frame(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    cmd: int,
    length: int,
) -> None:
    """Test data update with BMS returning valid but too short frames."""

    patch_bms_timeout()
    monkeypatch.setattr(
        MockTDTBleakClient,
        "RESP",
        _PROTO_DEFS["16S6Tv0.0"] | {cmd: _truncate_frame(_PROTO_DEFS["16S6Tv0.0"][cmd], length)},
    )
    patch_bleak_client(MockTDTBleakClient)

    bms = BMS(generate_ble_device())

    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        await bms.update()

    await bms.disconnect()


@pytest.mark.parametrize(("throw_exception"), [True, False], ids=("throw", "error"))
async def test_init_fail(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, throw_exception: bool
) -> None:
    """Test that failing to initialize simply continues and tries to read data."""

    async def error_repsonse(*_args, **_kwargs) -> bytes:
        return b"\x00"

    async def throw_response(*_args, **_kwargs) -> bytes:
        msg = "MockTDTBleakClient"
        raise BleakDeviceNotFoundError(msg)

    monkeypatch.setattr(MockTDTBleakClient, "RESP", _PROTO_DEFS["16S6Tv0.0"])
    monkeypatch.setattr(
        MockTDTBleakClient,
        "read_gatt_char",
        throw_response if throw_exception else error_repsonse,
    )

    patch_bleak_client(MockTDTBleakClient)

    bms = BMS(generate_ble_device())

    if throw_exception:
        with pytest.raises(BMSConnectionError):
            assert not await bms.update()
    else:
        assert await bms.update() == _RESULT_DEFS["16S6Tv0.0"]

    await bms.disconnect()


@pytest.mark.parametrize(
    "problem_response",
    [
        (
            {  # 4 cell messages
                0x8C: (_PROTO_DEFS["4S4Tv0.0"][0x8C]),
                0x8D: (
                    b"\x7e\x00\x41\x03\x00\x8d\x00\x18\x04\x00\x00\x00\x00\x04\x00\x00"
                    b"\x00\x00\x00\x00\x00\x00\x00\x01\x06\x09\x00\x00\x18\x00\x00\x00"
                    b"\x4f\x65\x0d"  #          ^^  ^^ problem bits
                ),
            },
            "first_bit_4cell",
        ),
        (
            {  # 4 cell messages
                0x8C: (_PROTO_DEFS["4S4Tv0.0"][0x8C]),
                0x8D: (
                    b"\x7e\x00\x41\x03\x00\x8d\x00\x18\x04\x00\x00\x00\x00\x04\x00\x00"
                    b"\x00\x00\x00\x00\x00\x00\x80\x00\x06\x09\x00\x00\x18\x00\x00\x00"
                    b"\x37\x6f\x0d"  #          ^^  ^^ problem bits
                ),
            },
            "last_bit_4cell",
        ),
        (
            {  # 16 cell message
                0x8C: (_PROTO_DEFS["16S6Tv0.0"][0x8C]),
                0x8D: (
                    b"\x7e\x00\x01\x03\x00\x8d\x00\x27\x10\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                    b"\x00\x00\x00\x00\x00\x00\x06\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x01"
                    b"\x0e\x01\x00\x00\x18\x00\x00\x00\x00\xce\x2a\x0d"  #     problem bits ^^  ^^
                ),
            },
            "first_bit_16cell",
        ),
        (
            {  # 16 cell message
                0x8C: (_PROTO_DEFS["16S6Tv0.0"][0x8C]),
                0x8D: (
                    b"\x7e\x00\x01\x03\x00\x8d\x00\x27\x10\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                    b"\x00\x00\x00\x00\x00\x00\x06\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x80\x00"
                    b"\x0e\x01\x00\x00\x18\x00\x00\x00\x00\xc9\xd2\x0d"  #     problem bits ^^  ^^
                ),
            },
            "last_bit_16cell",
        ),
    ],
    ids=lambda param: param[1],
)
async def test_problem_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    problem_response: tuple[dict[int, bytes], str],
) -> None:
    """Test data update with BMS returning error flags."""

    patch_bms_timeout()
    monkeypatch.setattr(MockTDTBleakClient, "RESP", problem_response[0])
    patch_bleak_client(MockTDTBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=False))

    result: BMSSample = await bms.update()
    assert result.get("problem", False)  # we expect a problem
    assert result.get("problem_code", 0) == (
        0x1 if problem_response[1].startswith("first_bit") else 0x8000
    )

    await bms.disconnect()
