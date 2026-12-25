"""Test the Daly BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.exc import BleakError
from bleak.uuids import normalize_uuid_str
import pytest

from aiobmsble import BMSConfig, BMSInfo, BMSSample, TempSensor as TS, TSKind
from aiobmsble.bms.daly_bms import BMS
from aiobmsble.plugin import crc_modbus
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

FET_INFO: Final[bytes] = b"\xd2\x03\x00\x3e\x00\x09\xf7\xa3"

_PROTO_DEFS: Final[dict[int, dict[bytes, bytes]]] = {
    0xD2: {
        b"\xd2\x03\x00\x00\x00\x3e\xd7\xb9": (
            b"\xd2\x03\x7c\x10\x1f\x10\x29\x10\x33\x10\x3d\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x3c\x00\x3d\x00\x3e\x00\x3f\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x8c\x75\x4e\x03\x84\x10\x3d\x10\x1f\x00\x00\x00\x00\x00\x00\x0d"
            b"\x80\x00\x04\x00\x04\x00\x39\x00\x01\x00\x00\x00\x01\x10\x2e\x01\x41\x00\x2a\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\xa0\xdf"
        ),  # voltage 14.0 V, current 3.0 A, battery_level 90 %, cycles 57,
        # cycle_charge 345.6 Ah, numTemp 4, temperature 21.5 C, cycle_energy 4838.4 Wh,
        # power 42.0 W, charging, runtime none, delta_cell_voltage 0.321 V
        FET_INFO: (
            b"\xd2\x03\x12\x00\x00\x00\x00\x75\x30\x00\x00\x00\x4e\xff\xff\xff\xff\xff\xff\xff"
            b"\xff\x0b\x4e"
        ),
        b"\xd2\x03\x00\xa9\x00\x20\x87\x91": (
            b"\xd2\x03\x40\x54\x30\x30\x4b\x5f\x33\x32\x31\x30\x34\x32\x5f\x31\x31\x00\x00\x48"
            b"\x32\x2e\x30\x5f\x31\x30\x33\x52\x5f\x33\x30\x39\x46\x39\x46\x32\x30\x32\x34\x30"
            b"\x32\x32\x39\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x55\x41"
        ),
    },
    0x81: {
        b"\x81\x03\x00\x00\x00\x40\x5b\xfa": (
            b"\x51\x03\x80\x0c\xd1\x0c\x90\x0c\xa3\x0c\xd4\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\xff\x00\xff\x00\xff"
            b"\x00\xff\x00\xff\x00\xff\x00\xff\x00\xff\x00\x82\x75\x28\x00\x70\x00\x48\x00\x04\x00"
            b"\x02\x0c\xd4\x00\x04\x72\x01"
        ),
        b"\x81\x03\x00\x41\x00\x3e\x8b\xce": (
            b"\x51\x03\x7c\x00\x02\x00\x44\x00\xff\x00\x00\x00\xff\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\xc9\x00\x00\x00\x00\x75\x30\x00\x00\x00\x00\x00\x00\x00\x01\x00\x01\x00"
            b"\x00\x00\x00\x00\x00\x0c\xba\x00\x09\x00\x00\x00\x45\x00\xff\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x75\x30\x1a\x06\x05\x09\x22\x10\x4a\xec\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x75\x30\x00\x30\x00\x70\x00\x00\x00\x00\x00\x00\x00\x02\x00\x00\x80\x00\x00\x00"
            b"\x75\x30\x0b\x7d\xff\xfe\xff\xfe\x00\x00\x7f\xf6\xff\xff\xff\xff\xff\xff\xff\xff\x00"
            b"\x02\x30\x7a"
        ),
        b"\x81\x03\x01\x78\x00\x4a\x5a\x18": (
            b"\x51\x03\x94\x31\x32\x5f\x32\x36\x30\x31\x32\x30\x5f\x4b\x30\x30\x54\x48\x32\x2e\x31"
            b"\x5f\x31\x30\x33\x45\x5f\x33\x30\x58\x46\x44\x4c\x5f\x48\x4b\x4d\x53\x5f\x33\x2e\x32"
            b"\x2e\x45\x00\x32\x32\x31\x4c\x44\x30\x31\x31\x31\x31\x31\x31\x31\x31\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x32\x30\x32\x36\x30\x35\x33\x30\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\xb1\xcb"
        ),
    },
}

# recorded from a Daly Smart Active Balancer (16S, 1 A), which answers with several seconds delay
_BALANCER_RESP: Final[dict[bytes, bytes]] = {
    b"\xd2\x03\x00\x00\x00\x3e\xd7\xb9": (
        b"\xd2\x03\x7c\x0c\xfd\x0c\xfd\x0d\x0c\x0d\x53\x0d\x53\x0d\x35\x0d\x52\x0d\x52\x0d"
        b"\x08\x0d\x55\x0d\x55\x0d\x6c\x0d\x6b\x0c\xfd\x0d\x54\x0d\x4b\x00\x00\x00\x00\x00"
        b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
        b"\x00\x00\x00\x00\x00\x00\x00\x00\x56\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02"
        b"\x1d\x0d\x3a\x02\x1d\x75\x30\x00\x00\x0d\x6a\x0c\xfc\x00\x56\x00\x56\x00\x02\x00"
        b"\x00\x00\x10\x00\x01\x00\x00\x00\x01\x00\x00\x00\x00\x0d\x3a\x00\x6e\x00\x00\x00"
        b"\x00\x00\x00\x00\x00\x00\x00\x9c\xc7"
    ),
    FET_INFO: (
        b"\xd2\x03\x12\x00\x00\x00\x01\x75\x3a\x00\x01\xff\xff\x00\x00\x00\x00\x00\x00\x00"
        b"\x00\x9a\x98"
    ),
    b"\xd2\x03\x00\xa9\x00\x20\x87\x91": (
        b"\xd2\x03\x40\x42\x4e\x30\x30\x5f\x39\x30\x39\x30\x35\x32\x5f\x30\x33\x00\x00\x45"
        b"\x33\x30\x33\x2d\x30\x33\x32\x44\x47\x2d\x53\x4d\x42\x00\x00\x00\x00\x00\x00\x00"
        b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
        b"\x00\x00\x00\x00\x00\x00\x00\x81\x36"
    ),
}

_RESULT_DEFS: Final[dict[int, BMSSample]] = {
    0xD2: {
        "voltage": 14.0,
        "current": 3.0,
        "battery_level": 90.0,
        "cycles": 57,
        "cycle_charge": 345.6,
        "cell_voltages": [4.127, 4.137, 4.147, 4.157],
        "cell_count": 4,
        "delta_cell_voltage": 0.321,
        "temp_count": 4,
        "cycle_energy": 4838.4,
        "power": 42.0,
        "battery_charging": True,
        "problem": False,
        "problem_code": 0,
        "charge_mosfet": False,
        "discharge_mosfet": True,
        "balancing_cells": 1,
        "balancer": True,
        "temperatures": [
            TS(38.0, TSKind.MOSFET),
            TS(20.0, TSKind.GENERIC),
            TS(21.0, TSKind.GENERIC),
            TS(22.0, TSKind.GENERIC),
            TS(23.0, TSKind.GENERIC),
        ],
    },
    0x81: {
        "voltage": 13.0,
        "current": -0.8,
        "battery_level": 11.2,
        "cell_count": 4,
        "temp_count": 2,
        "cell_voltages": [
            3.281,
            3.216,
            3.235,
            3.284,
        ],
        "temperatures": [TS(215.0, TSKind.GENERIC), TS(215.0, TSKind.GENERIC)],
        "battery_charging": False,
        "delta_cell_voltage": 0.068,
        "power": -10.4,
        "problem": False,
        "balancing_cells": 0,
        "balancer": False,
        "charge_mosfet": True,
        "cycle_energy": 261.3,
        "cycle_charge": 20.1,
        "cycles": 0,
        "discharge_mosfet": True,
        "heater": False,
        "problem_code": 0,
        "runtime": 90450,
    },
}

_DEV_DEFS: Final[dict[int, BMSInfo]] = {
    0xD2: {
        "hw_version": "H2.0_103R_309F9F",
        "sw_version": "T00K_321042_11",
    },
    0x81: {
        "hw_version": "DL_HKMS_3.2.E",
        "serial_number": "221LD011111111",
        "sw_version": "12_260120_K00TH2.1_103E_30XF",
    },
}


@pytest.fixture(name="protocol_type", params=_PROTO_DEFS.keys())
def proto(request: pytest.FixtureRequest) -> int:
    """Protocol fixture."""
    assert isinstance(request.param, int)
    return request.param


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockDalyBleakClient(MockBleakClient):
    """Emulate a Daly BMS BleakClient."""

    _FCT_READ: Final[int] = 0x03
    FET_AVAIL: bool = True
    RESP: Final[dict[bytes, bytes]] = _PROTO_DEFS[0xD2]

    def _response(
        self, char_specifier: BleakGATTCharacteristic | int | str | UUID, data: Buffer
    ) -> bytes:
        if (
            isinstance(char_specifier, str)
            and normalize_uuid_str(char_specifier) == normalize_uuid_str("fff2")
            and bytes(data)[0] == next(iter(MockDalyBleakClient.RESP))[0]  # 1st resp
            and bytes(data)[1] == MockDalyBleakClient._FCT_READ
        ):
            if bytes(data) == FET_INFO and not self.FET_AVAIL:
                raise TimeoutError
            return MockDalyBleakClient.RESP.get(bytes(data), b"")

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
        self._notify_callback(
            "MockDalyBleakClient", bytearray(self._response(char_specifier, data))
        )


class MockDelayedBleakClient(MockDalyBleakClient):
    """Emulate a slow Daly device that delivers the previous response before the actual one."""

    _last: bytes = b""

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await MockBleakClient.write_gatt_char(self, char_specifier, data, response)
        assert self._notify_callback is not None
        current: Final[bytes] = _BALANCER_RESP[bytes(data)]
        self._notify_callback("MockDelayedBleakClient", bytearray(self._last))
        asyncio.get_running_loop().call_later(
            0.01, self._notify_callback, "MockDelayedBleakClient", bytearray(current)
        )
        self._last = current


class MockInvalidBleakClient(MockDalyBleakClient):
    """Emulate a Daly BMS BleakClient."""

    def _response(
        self, char_specifier: BleakGATTCharacteristic | int | str | UUID, data: Buffer
    ) -> bytes:
        if isinstance(char_specifier, str) and normalize_uuid_str(
            char_specifier
        ) == normalize_uuid_str("fff2"):
            return (
                b"\xd2\x03\x11\x10\x1f\x10\x29\x10\x33\x10\x3d\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x5d\x0f"
            )

        return b""

    async def disconnect(self) -> None:
        """Mock disconnect to raise BleakError."""
        raise BleakError


async def test_update(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    protocol_type: int,
    keep_alive_fixture: bool,
) -> None:
    """Test Daly BMS data update."""

    patch_bms_timeout()
    monkeypatch.setattr(MockDalyBleakClient, "RESP", _PROTO_DEFS[protocol_type])
    patch_bleak_client(MockDalyBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS[protocol_type]

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_update_nomos(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
) -> None:
    """Test Daly BMS data update."""

    monkeypatch.setattr(MockDalyBleakClient, "FET_AVAIL", False)

    patch_bleak_client(MockDalyBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig())

    assert await bms.update() == _RESULT_DEFS[0xD2] | {
        "temperatures": [20.0, 21.0, 22.0, 23.0],
    }

    await bms.disconnect()


async def test_device_info(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    protocol_type: int,
) -> None:
    """Test that the BMS returns initialized dynamic device information."""
    monkeypatch.setattr(MockDalyBleakClient, "RESP", _PROTO_DEFS[protocol_type])
    patch_bms_timeout()
    patch_bleak_client(MockDalyBleakClient)
    bms = BMS(generate_ble_device())
    assert await bms.device_info() == MockBleakClient.default_info | _DEV_DEFS[protocol_type]


@pytest.mark.parametrize(
    "test_seq",
    [
        # test ignore invalid MOS after valid read
        ((b"\x00\x30", (8.0,)), (b"\x00\x00", (-40.0,))),
        ((b"\x00\x30", (8.0,)), (b"\xff\xff", (65495.0,))),
        # test disabling of MOS read after initial invalid value
        ((b"\xff\xff", ()), (b"\x00\x30", ())),
        ((b"\x00\x00", ()), (b"\x00\x30", ())),
    ],
)
async def test_fet_excl(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    test_seq: tuple[tuple[bytearray, tuple[float, ...]], ...],
) -> None:
    """Test Daly BMS data update."""

    patch_bleak_client(MockDalyBleakClient)
    bms = BMS(generate_ble_device("cc:cc:cc:cc:cc:cc", "MockBLEdevice"))

    for response, expected in test_seq:
        fet_info: bytearray = bytearray(MockDalyBleakClient.RESP[FET_INFO])
        fet_info[BMS._MOSTEMP_POS : BMS._MOSTEMP_POS + 2] = response
        fet_info[-2:] = crc_modbus(fet_info[:-2]).to_bytes(2, byteorder="little")
        monkeypatch.setattr(
            MockDalyBleakClient,
            "RESP",
            _PROTO_DEFS[0xD2] | {FET_INFO: fet_info},
        )
        assert await bms.update() == _RESULT_DEFS[0xD2] | {
            "temperatures": [TS(v, TSKind.MOSFET) for v in expected]
            + [TS(v) for v in (20.0, 21.0, 22.0, 23.0)],
        }

    await bms.disconnect()


async def test_delayed_response(patch_bleak_client) -> None:
    """Test that late responses to previous requests are not used for the current one."""

    patch_bleak_client(MockDelayedBleakClient)

    bms = BMS(generate_ble_device())

    dev_info: Final[BMSInfo] = await bms.device_info()
    assert dev_info.get("sw_version") == "BN00_909052_03"
    assert dev_info.get("hw_version") == "E303-032DG-SMB"

    for _ in range(2):  # the second update does not request the MOS temperature anymore
        result: BMSSample = await bms.update()
        assert result.get("voltage") == 54.1
        assert result.get("delta_cell_voltage") == 0.11
        assert result.get("temperatures") == [TS(46.0)]
        assert result.get("cell_voltages") == [
            3.325,
            3.325,
            3.34,
            3.411,
            3.411,
            3.381,
            3.41,
            3.41,
            3.336,
            3.413,
            3.413,
            3.436,
            3.435,
            3.325,
            3.412,
            3.403,
        ]

    await bms.disconnect()


async def test_too_short_frame(patch_bleak_client, patch_bms_timeout) -> None:
    """Test data update with BMS returning valid but too short data."""

    patch_bms_timeout()
    patch_bleak_client(MockInvalidBleakClient)

    bms: BMS = BMS(generate_ble_device())
    with pytest.raises(TimeoutError):
        await bms.update()

    await bms.disconnect()


@pytest.mark.parametrize(
    "wrong_response",
    [
        b"invalid_value",
        (
            b"\xd2\x03\x7c\x10\x1f\x10\x29\x10\x33\x10\x3d\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x3c\x00\x3d\x00\x3e\x00\x3f\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x8c\x75\x4e\x03\x84\x10\x3d\x10\x1f\x00\x00\x00\x00\x00\x00\x0d"
            b"\x80\x00\x04\x00\x04\x00\x39\x00\x01\x00\x00\x00\x01\x10\x2e\x01\x41\x00\x2a\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\xde\xad"
        ),
        b"\xd2\x03",
    ],
    ids=[
        "invalid value",
        "wrong CRC",
        "too short",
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

    monkeypatch.setattr(MockDalyBleakClient, "_response", lambda _s, _c, _d: wrong_response)

    patch_bleak_client(MockDalyBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result

    await bms.disconnect()


@pytest.mark.parametrize(
    "problem_response",
    [
        (
            (
                b"\xd2\x03\x7c\x10\x1f\x10\x29\x10\x33\x10\x3d\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x3c\x00\x3d\x00\x3e\x00\x3f\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x8c\x75\x4e\x03\x84\x10\x3d\x10\x1f\x00\x00\x00\x00\x00\x00\x0d"
                b"\x80\x00\x04\x00\x04\x00\x39\x00\x01\x00\x00\x00\x01\x10\x2e\x01\x41\x00\x2a\x00"
                b"\x00\x00\x00\x00\x00\x00\x01\x61\x1f"
            ),
            "first_bit",
        ),
        (
            (
                b"\xd2\x03\x7c\x10\x1f\x10\x29\x10\x33\x10\x3d\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x3c\x00\x3d\x00\x3e\x00\x3f\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x8c\x75\x4e\x03\x84\x10\x3d\x10\x1f\x00\x00\x00\x00\x00\x00\x0d"
                b"\x80\x00\x04\x00\x04\x00\x39\x00\x01\x00\x00\x00\x01\x10\x2e\x01\x41\x00\x2a\x80"
                b"\x00\x00\x00\x00\x00\x00\x00\xa8\xbf"
            ),
            "last_bit",
        ),
    ],
    ids=lambda param: param[1],
)
async def test_problem_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    problem_response: tuple[bytes, str],
) -> None:
    """Test data update with BMS returning error flags."""

    patch_bms_timeout()
    monkeypatch.setattr(MockDalyBleakClient, "_response", lambda _s, _c, _d: problem_response[0])

    patch_bleak_client(MockDalyBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = await bms.update()
    assert result.get("problem", False)  # we expect a problem
    assert result.get("problem_code", 0) == (1 << (0 if problem_response[1] == "first_bit" else 63))

    await bms.disconnect()
