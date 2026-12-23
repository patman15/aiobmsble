"""Test the ANT implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer, Callable, Iterable
from typing import Any, Final
from uuid import UUID

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.exc import BleakGATTProtocolError, BleakGATTProtocolErrorCode
import pytest

from aiobmsble import (
    BMSConfig,
    BMSProblem,
    BMSSample,
    PrbType as PT,
    Severity as Sv,
    TempSensor as TS,
)
from aiobmsble.bms.ant_leg_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_ADDRESS = "aa:bb:cc:a2:34:56"
BT_FRAME_SIZE: Final[int] = 19  # ANT BMS frame size

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 54.2,
    "current": -0.0,
    "battery_level": 100,
    "cycle_charge": 139.992578,
    "total_charge": 188250,
    "design_capacity": 140,
    "cycle_energy": 7587.598,
    "cycles": 1344,
    "power": -0.0,
    "battery_charging": False,
    "cell_count": 16,
    "cell_voltages": [
        3.338,
        3.339,
        3.339,
        3.339,
        3.413,
        3.391,
        3.436,
        3.4,
        3.464,
        3.446,
        3.398,
        3.506,
        3.339,
        3.339,
        3.339,
        3.339,
    ],
    "delta_cell_voltage": 0.168,
    "temperatures": [TS(26), TS(29), TS(-5), TS(21)],
    "problem": True,
    "problem_code": 512,
    "problems": [BMSProblem(PT.CELL_OV, Sv.PROTECT, "Cell overvoltage")],
    "balancer": False,
    "charge_mosfet": False,
    "discharge_mosfet": True,
    "runtime": 169081843,
}

_RESULT_DEFS_CAP: Final[BMSSample] = {
    "voltage": 48.8,
    "current": -8.0,
    "battery_level": 41,
    "design_capacity": 170,
    "cycle_charge": 68.769939,
    "total_charge": 11109,
    "runtime": 16386097,
    "cell_count": 14,
    "cell_voltages": [
        3.498,
        3.484,
        3.492,
        3.47,
        3.484,
        3.472,
        3.508,
        3.479,
        3.509,
        3.509,
        3.496,
        3.473,
        3.486,
        3.468,
    ],
    "temperatures": [TS(22.0), TS(21.0), TS(21.0), TS(21.0)],
    "delta_cell_voltage": 0.041,
    "cycle_energy": 3355.973,
    "cycles": 65,
    "power": -390.4,
    "battery_charging": False,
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


class MockANTLEGACYBleakClient(MockBleakClient):
    """Emulate a ANT (legacy) BMS BleakClient."""

    CMDS: Final[dict[int, bytes]] = {
        BMS.ADR.STATUS: b"\xdb\xdb",
    }
    RESP: Final[dict[int, bytes]] = {
        BMS.ADR.STATUS: (
            b"\xaa\x55\xaa\xff\x02\x1e\x0d\x0a\x0d\x0b\x0d\x0b\x0d\x0b\x0d\x55\x0d\x3f\x0d\x6c\x0d"
            b"\x48\x0d\x88\x0d\x76\x0d\x46\x0d\xb2\x0d\x0b\x0d\x0b\x0d\x0b\x0d\x0b\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x64\x00\x00\x00\x00\x08\x58\x1e\x02\x0b"
            b"\x38\x79\x53\x0a\x13\xfb\xf3\x00\x1a\x00\x1d\xff\xfb\x00\x15\x00\x00\x00\x00\x02\x01"
            b"\x02\x00\x00\x00\x00\x00\x00\x00\x00\x00\x0c\x0d\xb2\x01\x0d\x0a\x0d\x39\x10\xff\xef"
            b"\x00\x80\x00\x00\x00\x00\x00\x00\x0b\x50\x34\x09\x0f\x0d"
        ),
    }
    REQUIRED_PASS: bytes = bytes(8)
    _pass: bytearray

    def __init__(
        self,
        address_or_ble_device: BLEDevice,
        disconnected_callback: Callable[[BleakClient], None] | None,
        services: Iterable[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize a client with isolated authentication state."""
        super().__init__(address_or_ble_device, disconnected_callback, services, **kwargs)
        self._pass = bytearray(8)

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""

        assert self._notify_callback, "write to characteristics but notification not enabled"

        _frame = bytes(data)

        if _frame.startswith(b"\xa5\xa5") and _frame[2] in range(0xF1, 0xF5):
            pos: int = (_frame[2] - 0xF1) * 2
            self._pass[pos : pos + 2] = _frame[3:5]
            return

        if self._pass != self.REQUIRED_PASS:
            raise BleakGATTProtocolError(
                BleakGATTProtocolErrorCode.INSUFFICIENT_AUTHORIZATION
            )

        if _frame[:2] in self.CMDS.values():
            resp: bytearray = bytearray(self.RESP.get(_frame[2], b""))
            for notify_data in [
                resp[i : i + BT_FRAME_SIZE] for i in range(0, len(resp), BT_FRAME_SIZE)
            ]:
                self._notify_callback("MockANTBleakClient", notify_data)


async def test_update(patch_bms_timeout, patch_bleak_client, keep_alive_fixture) -> None:
    """Test ANT BMS data update."""

    patch_bms_timeout()
    patch_bleak_client(MockANTLEGACYBleakClient)

    bms = BMS(
        generate_ble_device(BT_ADDRESS, "MockBLEdevice"),
        config=BMSConfig(keep_alive=keep_alive_fixture),
    )

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize(
    "secret",
    ["12345678", "123wrong", "invalid"],
    ids=["correct_secret", "wrong_secret", "invalid_secret"],
)
async def test_update_secret(
    monkeypatch: pytest.MonkeyPatch, patch_bms_timeout, patch_bleak_client, secret: str
) -> None:
    """Test ANT BMS data update with password."""

    patch_bms_timeout()
    monkeypatch.setattr(  # set correct password
        MockANTLEGACYBleakClient, "REQUIRED_PASS", "12345678".encode("ASCII")
    )
    patch_bleak_client(MockANTLEGACYBleakClient)

    bms = BMS(generate_ble_device(), BMSConfig(secret=secret))

    if secret == "123wrong":
        with pytest.raises(TimeoutError):
            await bms.async_update()
    elif secret == "invalid":
        with pytest.raises(ValueError, match="Secret must be 8 characters long"):
            await bms.async_update()
    else:
        assert await bms.async_update() == _RESULT_DEFS

    await bms.disconnect()


async def test_update_with_design_cap(monkeypatch, patch_bms_timeout, patch_bleak_client) -> None:
    """Test ANT BMS data update with 0% battery SOC."""

    patch_bms_timeout()

    monkeypatch.setattr(
        MockANTLEGACYBleakClient,
        "RESP",
        MockANTLEGACYBleakClient.RESP
        | {
            BMS.ADR.STATUS: bytearray(
                b"\xaa\x55\xaa\xff\x01\xe8\x0d\xaa\x0d\x9c\x0d\xa4\x0d\x8e\x0d\x9c\x0d\x90\x0d\xb4"
                b"\x0d\x97\x0d\xb5\x0d\xb5\x0d\xa8\x0d\x91\x0d\x9e\x0d\x8c\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x50\x29\x0a\x21\xfe\x80\x04"
                b"\x19\x58\x93\x00\xa9\x84\x0f\x00\xfa\x08\x31\x00\x16\x00\x15\x00\x15\x00\x15\x00"
                b"\x15\x00\x15\x01\x01\x00\x03\xe8\x00\x17\x00\x00\x00\x01\x86\x09\x0d\xb5\x0e\x0d"
                b"\x8c\x0d\x9f\x0e\x00\x00\x00\x70\x00\x6b\x02\xac\x00\x00\x00\x00\x40\x01\x15\xf4"
            )
        },
    )

    patch_bleak_client(MockANTLEGACYBleakClient)

    bms = BMS(generate_ble_device(BT_ADDRESS, "MockBLEdevice"))

    assert await bms.update() == _RESULT_DEFS_CAP

    await bms.disconnect()


async def test_update_empty_battery(monkeypatch, patch_bms_timeout, patch_bleak_client) -> None:
    """Test ANT BMS data update with 0% battery SOC."""

    patch_bms_timeout()

    monkeypatch.setattr(
        MockANTLEGACYBleakClient,
        "RESP",
        MockANTLEGACYBleakClient.RESP
        | {
            BMS.ADR.STATUS: (
                b"\xaa\x55\xaa\xff\x02\x1e\x0d\x0a\x0d\x0b\x0d\x0b\x0d\x0b\x0d\x55\x0d\x3f\x0d\x6c"
                b"\x0d\x48\x0d\x88\x0d\x76\x0d\x46\x0d\xb2\x0d\x0b\x0d\x0b\x0d\x0b\x0d\x0b\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
                b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x08"
                b"\x58\x1e\x02\x0b\x38\x79\x53\x0a\x13\xfb\xf3\x00\x1a\x00\x1d\xff\xfb\x00\x15\x00"
                b"\x00\x00\x00\x02\x01\x02\x00\x00\x00\x00\x00\x00\x00\x00\x00\x0c\x0d\xb2\x01\x0d"
                b"\x0a\x0d\x39\x10\xff\xef\x00\x80\x00\x00\x00\x00\x00\x00\x0b\x50\x34\x09\x0e\xa9"
            )
        },
    )

    patch_bleak_client(MockANTLEGACYBleakClient)

    bms = BMS(generate_ble_device(BT_ADDRESS, "MockBLEdevice"))

    _expected: BMSSample = _RESULT_DEFS.copy() | {
        "battery_level": 0.0,
        "problems": [
            BMSProblem(PT.CELL_OV, Sv.PROTECT, "Cell overvoltage"),
            BMSProblem(PT.LOW_SOC, Sv.WARN, "Low state of charge"),
        ],
    }
    _expected.pop("design_capacity")
    _expected.pop("cycles")
    assert await bms.update() == _expected

    await bms.disconnect()


@pytest.mark.parametrize(
    "wrong_response",
    [
        b"\x6e" + MockANTLEGACYBleakClient.RESP[BMS.ADR.STATUS][1:],
        b"\xaa\x55\xaa\xfe" + MockANTLEGACYBleakClient.RESP[BMS.ADR.STATUS][4:],
        b"\xaa\x55\xaa",
        MockANTLEGACYBleakClient.RESP[BMS.ADR.STATUS] + b"\xff",
        MockANTLEGACYBleakClient.RESP[BMS.ADR.STATUS][:-2] + b"\xff\xff",
        bytes(1),
    ],
    ids=[
        "wrong_SOF",
        "unknown_type",
        "too_short",
        "too_long",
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
        MockANTLEGACYBleakClient,
        "RESP",
        MockANTLEGACYBleakClient.RESP | {BMS.ADR.STATUS: wrong_response},
    )

    patch_bleak_client(MockANTLEGACYBleakClient)

    bms = BMS(generate_ble_device(BT_ADDRESS, "MockBLEdevice"))

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()
