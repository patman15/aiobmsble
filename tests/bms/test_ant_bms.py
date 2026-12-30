"""Test the ANT implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from aiobmsble import (
    BMSConfig,
    BMSProblem,
    BMSSample,
    PrbType as PT,
    Severity as Sv,
    TempSensor as TS,
    TSKind,
)
from aiobmsble.bms.ant_bms import BMS
from aiobmsble.plugin import crc_modbus
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_FRAME_SIZE: Final[int] = 20  # ANT BMS frame size

_RESULT_DEFS: Final[BMSSample] = {
    "cell_count": 22,
    "temp_count": 4,
    "voltage": 50.88,
    "current": -2.1,
    "battery_level": 10,
    "battery_health": 100,
    "cycle_charge": 9.957766,
    "design_capacity": 80,
    "total_charge": 15265,
    "cycles": 190,
    "cycle_energy": 506.651,
    "power": -106.0,
    "runtime": 17070,
    "battery_charging": False,
    "cell_voltages": [
        2.334,
        2.331,
        2.334,
        2.333,
        2.333,
        2.334,
        2.336,
        2.334,
        2.191,
        2.19,
        2.192,
        2.338,
        2.283,
        2.336,
        2.336,
        2.335,
        2.334,
        2.335,
        2.334,
        2.335,
        2.337,
        2.335,
    ],
    "temperatures": [TS(29.0)] * 4 + [TS(30.0, TSKind.MOSFET), TS(30.0, TSKind.BALANCER)],
    "delta_cell_voltage": 0.148,
    "problem": False,
    "problem_code": 0,
    "problems": [],
    "balancer": False,
    "charge_mosfet": True,
    "discharge_mosfet": True,
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockANTBleakClient(MockBleakClient):
    """Emulate a ANT BMS BleakClient."""

    CMDS: Final[dict[int, bytes]] = {
        0x01: b"\x7e\xa1\x01\x00\x00\xbe\x18\x55\xaa\x55",
        0x02: b"\x7e\xa1\x02\x6c\x02\x20\x58\xc4\xaa\x55",
    }
    REQUIRE_PASS: bool = False
    _unlocked = False
    DEFAULT_PASS_MSG = (  # password is "12345678" in ASCII
        b"\x7e\xa1\x23\x01\x6a\x08\x31\x32\x33\x34\x35\x36\x37\x38\xd9\xee\xaa\x55"
    )
    RESP: Final[dict[int, bytes]] = {
        0x1: (
            b"\x7e\xa1\x11\x00\x00\x9e\x05\x04\x04\x16\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x88\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x1e\x09\x1b\x09\x1e\x09"
            b"\x1d\x09\x1d\x09\x1e\x09\x20\x09\x1e\x09\x8f\x08\x8e\x08\x90\x08\x22\x09\xeb\x08"
            b"\x20\x09\x20\x09\x1f\x09\x1e\x09\x1f\x09\x1e\x09\x1f\x09\x21\x09\x1f\x09\x1d\x00"
            b"\x1d\x00\x1d\x00\x1d\x00\x1e\x00\x1e\x00\xe0\x13\x15\x00\x0a\x00\x64\x00\x01\x01"
            b"\x00\x00\x00\xb4\xc4\x04\x86\xf1\x97\x00\x3a\xed\xe8\x00\x6a\x00\x00\x00\xa1\xf2"
            b"\xc0\x03\x00\x00\x00\x00\x22\x09\x0c\x00\x8e\x08\x0a\x00\x94\x00\x08\x09\x00\x00"
            b"\x6d\x00\x6a\x00\xaf\x02\xf3\xfa\x4c\x74\xe5\x00\x28\x66\xec\x00\xc3\x5d\x62\x00"
            b"\xcc\xb3\x92\x00\xed\xc8\xaa\x55"
        ),
        0x2: (
            b"\x7e\xa1\x12\x6c\x02\x20\x32\x34\x42\x48\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x32\x34\x42\x48\x55\x42\x30\x30\x2d\x32\x31\x31\x30\x32\x36\x41\x57\x96"
            b"\xff\x0b\x00\x00\x41\xf2\xaa\x55"
        ),
    }

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""

        assert self._notify_callback, "write to characteristics but notification not enabled"

        if bytes(data) == self.DEFAULT_PASS_MSG:
            self._unlocked = True

        if not self.REQUIRE_PASS or self._unlocked:
            resp: Final[bytearray] = bytearray(self.RESP.get(int(bytes(data)[2]), b""))
            for notify_data in [
                resp[i : i + BT_FRAME_SIZE] for i in range(0, len(resp), BT_FRAME_SIZE)
            ]:
                self._notify_callback("MockANTBleakClient", notify_data)


async def test_update(patch_bms_timeout, patch_bleak_client, keep_alive_fixture) -> None:
    """Test ANT BMS data update."""

    patch_bms_timeout()
    patch_bleak_client(MockANTBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize("secret", ["12345678", "wrong"], ids=["correct_secret", "wrong_secret"])
async def test_update_secret(
    monkeypatch: pytest.MonkeyPatch, patch_bms_timeout, patch_bleak_client, secret: str
) -> None:
    """Test ANT BMS data update with password."""

    patch_bms_timeout()
    monkeypatch.setattr(MockANTBleakClient, "REQUIRE_PASS", True)
    patch_bleak_client(MockANTBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(secret=secret))
    if secret == "wrong":
        with pytest.raises(TimeoutError):
            await bms.update()
    else:
        assert await bms.update() == _RESULT_DEFS

    await bms.disconnect()


async def test_device_info(patch_bleak_client) -> None:
    """Test that the BMS returns initialized dynamic device information."""
    patch_bleak_client(MockANTBleakClient)
    bms = BMS(generate_ble_device())
    assert await bms.device_info() == MockBleakClient.default_info | {
        "hw_version": "24BH",
        "sw_version": "24BHUB00-211026A",
    }


@pytest.mark.parametrize(
    "wrong_response",
    [
        b"\x6e" + MockANTBleakClient.RESP[0x1][1:],
        b"\x7e\xa1\x12" + MockANTBleakClient.RESP[0x1][3:],
        b"\x7e\xa1\x1f" + MockANTBleakClient.RESP[0x1][3:],
        b"\x7e\xa1\x11\x00\x00\x01" + MockANTBleakClient.RESP[0x1][6:],
        MockANTBleakClient.RESP[0x1][:-2] + b"\xa1\x55",
        b"\x7e\xa1\x11",
        MockANTBleakClient.RESP[0x1][:-4] + b"\xff\xff\xaa\x55",
        bytes(1),
    ],
    ids=[
        "wrong_SOF",
        "wrong_type",
        "unknown_type",
        "wrong_length",
        "wrong_EOF",
        "too_short",
        "wrong_CRC",
        "empty_response",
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

    monkeypatch.setattr(
        MockANTBleakClient,
        "RESP",
        MockANTBleakClient.RESP | {0x1: bytearray(wrong_response)},
    )

    patch_bleak_client(MockANTBleakClient)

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
                b"\x7e\xa1\x11\x00\x00\x9e\x05\x04\x04\x16\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x88\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x1e\x09\x1b\x09\x1e\x09"
                b"\x1d\x09\x1d\x09\x1e\x09\x20\x09\x1e\x09\x8f\x08\x8e\x08\x90\x08\x22\x09\xeb\x08"
                b"\x20\x09\x20\x09\x1f\x09\x1e\x09\x1f\x09\x1e\x09\x1f\x09\x21\x09\x1f\x09\x1d\x00"
                b"\x1d\x00\x1d\x00\x1d\x00\x1e\x00\x1e\x00\xe0\x13\x15\x00\x0a\x00\x64\x00\x02\x02"
                b"\x00\x00\x00\xb4\xc4\x04\x86\xf1\x97\x00\x3a\xed\xe8\x00\x6a\x00\x00\x00\xa1\xf2"
                b"\xc0\x03\x00\x00\x00\x00\x22\x09\x0c\x00\x8e\x08\x0a\x00\x94\x00\x08\x09\x00\x00"
                b"\x6d\x00\x6a\x00\xaf\x02\xf3\xfa\x4c\x74\xe5\x00\x28\x66\xec\x00\xc3\x5d\x62\x00"
                b"\xcc\xb3\x92\x00\x4d\x04\xaa\x55"
            ),
            "low_value",
        ),
        (
            (
                b"\x7e\xa1\x11\x00\x00\x9e\x05\x04\x04\x16\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x88\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x1e\x09\x1b\x09\x1e\x09"
                b"\x1d\x09\x1d\x09\x1e\x09\x20\x09\x1e\x09\x8f\x08\x8e\x08\x90\x08\x22\x09\xeb\x08"
                b"\x20\x09\x20\x09\x1f\x09\x1e\x09\x1f\x09\x1e\x09\x1f\x09\x21\x09\x1f\x09\x1d\x00"
                b"\x1d\x00\x1d\x00\x1d\x00\x1e\x00\x1e\x00\xe0\x13\x15\x00\x0a\x00\x64\x00\x0e\x0e"
                b"\x00\x00\x00\xb4\xc4\x04\x86\xf1\x97\x00\x3a\xed\xe8\x00\x6a\x00\x00\x00\xa1\xf2"
                b"\xc0\x03\x00\x00\x00\x00\x22\x09\x0c\x00\x8e\x08\x0a\x00\x94\x00\x08\x09\x00\x00"
                b"\x6d\x00\x6a\x00\xaf\x02\xf3\xfa\x4c\x74\xe5\x00\x28\x66\xec\x00\xc3\x5d\x62\x00"
                b"\xcc\xb3\x92\x00\xc8\xf6\xaa\x55"
            ),
            "high_value",
        ),
    ],
    ids=lambda param: param[1],
)
async def test_problem_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bms_timeout,
    patch_bleak_client,
    problem_response: tuple[bytes, str],
) -> None:
    """Test data update with BMS returning error flags."""

    patch_bms_timeout()
    monkeypatch.setattr(
        MockANTBleakClient,
        "RESP",
        MockANTBleakClient.RESP | {0x1: problem_response[0]},
    )

    patch_bleak_client(MockANTBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = await bms.update()
    low: bool = problem_response[1] == "low_value"
    assert result == _RESULT_DEFS | {
        "problem": True,
        "problem_code": (0x202 if low else 0xE0E),
        "problems": (
            [
                BMSProblem(PT.CELL_UV, Sv.PROTECT, "Cell undervoltage"),
                BMSProblem(PT.CELL_OV, Sv.PROTECT, "Cell overvoltage"),
            ]
            if low
            else [
                BMSProblem(PT.FET_FAILURE, Sv.FAULT, "Discharge MOSFET failed to open"),
                BMSProblem(PT.FET_LOCKED, Sv.INFO, "Charge MOSFET manually closed"),
            ]
        ),
        "charge_mosfet": False,
        "discharge_mosfet": False,
    }

    await bms.disconnect()


@pytest.mark.parametrize(
    ("discharge_state", "charge_state", "expected"),
    [
        (
            0x0B,
            0x01,
            {
                "problem": False,
                "problem_code": 0x000B,
                "problems": [BMSProblem(PT.OTHER, Sv.INFO, "Charger connected")],
                "charge_mosfet": True,
                "discharge_mosfet": False,
            },
        ),
        (
            0x01,
            0x0E,
            {
                "problem": False,
                "problem_code": 0x0E00,
                "problems": [BMSProblem(PT.FET_LOCKED, Sv.INFO, "Charge MOSFET manually closed")],
                "charge_mosfet": False,
                "discharge_mosfet": True,
            },
        ),
        (
            0x01,
            0x13,
            {
                "problem": True,
                "problem_code": 0x1300,
                "problems": [BMSProblem(PT.UNKNOWN, Sv.WARN, "Unknown problem value 0x13")],
                "charge_mosfet": False,
                "discharge_mosfet": True,
            },
        ),
    ],
    ids=["charger_connected", "charge_manually_closed", "unknown_charge_state"],
)
async def test_fet_states(
    monkeypatch: pytest.MonkeyPatch,
    patch_bms_timeout,
    patch_bleak_client,
    discharge_state: int,
    charge_state: int,
    expected: BMSSample,
) -> None:
    """Test that charge and discharge MOSFET states are decoded independently."""

    frame: bytearray = bytearray(MockANTBleakClient.RESP[0x1])
    pos: Final[int] = 46 + (frame[BMS._TEMP_POS] + frame[BMS._CELL_COUNT]) * 2
    frame[pos : pos + 2] = bytes([discharge_state, charge_state])
    frame[-4:-2] = crc_modbus(frame[1:-4]).to_bytes(2, "little")

    patch_bms_timeout()
    monkeypatch.setattr(MockANTBleakClient, "RESP", MockANTBleakClient.RESP | {0x1: frame})
    patch_bleak_client(MockANTBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == _RESULT_DEFS | expected

    await bms.disconnect()


async def test_charging(
    monkeypatch: pytest.MonkeyPatch, patch_bms_timeout, patch_bleak_client
) -> None:
    """Test that current and power are positive while charging (ANT-BLE20PHUB, 8 cells)."""

    patch_bms_timeout()
    monkeypatch.setattr(
        MockANTBleakClient,
        "RESP",
        MockANTBleakClient.RESP
        | {
            0x1: (
                b"\x7e\xa1\x11\x00\x00\x7e\x05\x02\x02\x08\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\xc4\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x0b\x0d\x08\x0d\x0e\x0d"
                b"\x02\x0d\x15\x0d\x11\x0d\x15\x0d\xf7\x0c\xd8\xff\xd8\xff\x12\x00\x13\x00\x6d\x0a"
                b"\x83\xff\x1b\x00\x64\x00\x01\x01\x00\x00\x40\x67\x9a\x0e\x67\xdd\x25\x04\xff\xa5"
                b"\xbe\x01\xb3\xfe\xff\xff\x58\x66\xbb\x03\x00\x00\x00\x00\x15\x0d\x05\x00\xf7\x0c"
                b"\x08\x00\x1e\x00\x0a\x0d\xff\xff\x80\x00\x7c\x00\xaa\x02\xf2\xfa\x42\x8e\xd4\x01"
                b"\xbd\xbd\xa8\x01\xe0\xef\x99\x01\x94\x6f\xa7\x00\x8c\xe1\xaa\x55"
            )
        },
    )
    patch_bleak_client(MockANTBleakClient)

    bms = BMS(generate_ble_device())
    result: Final[BMSSample] = await bms.update()

    assert result.get("battery_charging") is True
    assert result.get("current") == 12.5
    assert result.get("power") == 333.0
    assert "runtime" not in result

    await bms.disconnect()
