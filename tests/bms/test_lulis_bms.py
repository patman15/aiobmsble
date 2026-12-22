"""Test the LULIS BMS implementation.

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
    BMSSample,
    Limit,
    PrbType as PT,
    Severity,
    TempSensor as TS,
    Threshold,
)
from aiobmsble.bms.lulis_bms import BMS
from aiobmsble.exceptions import BMSDataError
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

# Captured payloads from LULIS 72V 40Ah pack, see BMS_BLE-HA issue #879,
# wrapped in response frames using the protocol header and checksum.
# payload is 7 LE int16: trip (A), release (B), alarm (C), delays (D/E/F, x100 ms), enable (G).
# Replies include a trailing 0x3032 marker after the 14-byte threshold data.
# 0x28-0x31 voltage/current/temperature, 0x32-0x35 (soc, imbalances)
# 0x36/0x37 temperature (unit undocumented) and 0x38 (overcurrent, undocumented)
_PROTO_DEFS: Final[dict[int, bytes]] = {
    0x02: bytes.fromhex("3b7e010102144c523335395631335f4e303331783630410000002a"),
    0x05: bytes.fromhex("3b7e0101051a41454a4342483130414d423131303032000000000000000000009c"),
    0x1E: bytes.fromhex(
        "3b7e01011e263a1f000060136300040d0000020d0c000200680b0000650b0100000000000000000000009300d3"
    ),
    0x1F: bytes.fromhex("3b7e01011f080300680b650b6e0b41"),
    0x20: bytes.fromhex(
        "3b7e010120351800000000040d040d040d040d040d040d040d040d040d040d040d040d"
        "020d020d020d020d020d020d020d020d020d020d020d010da7"
    ),
    0x09: bytes.fromhex("3b7e01010908b80b1400a00fa00f01"),
    0x28: bytes.fromhex("3b7e01012810420eac0dac0d140005000a00010030323b"),
    0x29: bytes.fromhex("3b7e01012910c409f00af00a140005000a00010030323b"),
    0x2A: bytes.fromhex("3b7e01012a103822d020d0200a0005000a0001003032ab"),
    0x2B: bytes.fromhex("3b7e01012b107017401a401a0a0005000a0001003032ad"),
    0x2C: bytes.fromhex("3b7e01012c10b004fbffe8031e0005000a000100303220"),
    0x2D: bytes.fromhex("3b7e01012d102003fbffbc021e0005000a000100303263"),
    0x2E: bytes.fromhex("3b7e01012e10350dd10cd10c1e0005000a000100303285"),
    0x2F: bytes.fromhex("3b7e01012f10d10c9f0c9f0c1e0005000a0001003032bd"),
    0x30: bytes.fromhex("3b7e010130107f09e309e3091e0005000a0001003032eb"),
    0x31: bytes.fromhex("3b7e01013110ab0add0add0a1e0005000a00010030320f"),
    0x32: bytes.fromhex("3b7e01013210000000000000000000000000000030325f"),
    0x33: bytes.fromhex("3b7e010133100000000000000000000000000000303260"),
    0x34: bytes.fromhex("3b7e010134100000000000000000000000000000303261"),
    0x35: bytes.fromhex("3b7e01013510930e9f0c9f0c0a000a000a000000303277"),
    0x36: bytes.fromhex("3b7e01013610c50e670d670d0a000a000a00010030323d"),
    0x37: bytes.fromhex("3b7e01013710cb0d670d670d0a000a000a000000303242"),
    0x38: bytes.fromhex("3b7e0101380e0807fbff40060a0014000a00010079"),
}

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 79.94,
    "current": 0.0,
    "balancer": False,
    "balancing_cells": 0,
    "battery_level": 99.2,
    "battery_health": 99,
    "battery_charging": False,
    "power": 0.0,
    "problem": False,
    "problem_code": 0,
    "charge_mosfet": False,
    "discharge_mosfet": True,
    "cycles": 20,
    "design_capacity": 40,
    "cycle_charge": 39.68,
    "cell_count": 24,
    "cell_voltages": [3.332] * 12 + [3.330] * 11 + [3.329],
    "delta_cell_voltage": 0.003,
    "cycle_energy": 3172.019,
    "problems": [],
    "temperatures": [TS(18.9), TS(18.6), TS(19.5)],
}


_LIMIT_DEFS: Final[dict[Limit, Threshold]] = {
    Limit.CELL_OVP: Threshold(trip=3.65, release=3.5, delay=2.0),
    Limit.CELL_UVP: Threshold(trip=2.5, release=2.8, delay=2.0),
    Limit.PACK_OVP: Threshold(trip=87.6, release=84.0, delay=1.0),
    Limit.PACK_UVP: Threshold(trip=60.0, release=67.2, delay=1.0),
    Limit.DISCHARGE_OCP: Threshold(trip=120.0, release=-5.0, delay=3.0),
    Limit.CHARGE_OCP: Threshold(trip=80.0, release=-5.0, delay=3.0),
    Limit.DISCHARGE_OTP: Threshold(trip=65.0, release=55.0, delay=3.0),
    Limit.CHARGE_OTP: Threshold(trip=55.0, release=50.0, delay=3.0),
    Limit.DISCHARGE_UTP: Threshold(trip=-30.0, release=-20.0, delay=3.0),
    Limit.CHARGE_UTP: Threshold(trip=0.0, release=5.0, delay=3.0),
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockLulisBleakClient(MockBleakClient):
    """Emulate a LULIS BMS BleakClient."""

    PACK: bytes = _PROTO_DEFS[0x1E]
    CHUNK: int = 0  # 0: send frames unfragmented
    SKIP: set[int] = set()  # commands that are not answered

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)
        assert self._notify_callback is not None
        cmd: Final[int] = bytes(data)[4]
        assert bytes(data) == BMS._cmd(cmd)
        if cmd in self.SKIP or cmd not in _PROTO_DEFS:
            return
        reply: bytes = self.PACK if cmd == 0x1E else _PROTO_DEFS[cmd]
        step: Final[int] = self.CHUNK or len(reply)
        for pos in range(0, len(reply), step):
            self._notify_callback("MockLulisBleakClient", bytearray(reply[pos : pos + step]))


def _with_checksum(frame: bytes) -> bytes:
    return frame[:-1] + (sum(frame[:-1]) & 0xFF).to_bytes(1)


def test_cmd() -> None:
    """Test read request construction."""
    assert BMS._cmd(0x1E) == b"\x3a\x7e\x01\x01\x1e\x00\xd8"


@pytest.mark.parametrize("chunk", [0, 7], ids=["complete", "fragmented"])
async def test_update(
    patch_bleak_client, monkeypatch: pytest.MonkeyPatch, keep_alive_fixture: bool, chunk: int
) -> None:
    """Test LULIS BMS data update."""
    patch_bleak_client(MockLulisBleakClient)
    monkeypatch.setattr(MockLulisBleakClient, "CHUNK", chunk)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))
    assert await bms.update() == _RESULT_DEFS

    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_device_info(patch_bleak_client) -> None:
    """Test that the BMS returns device information."""
    patch_bleak_client(MockLulisBleakClient)
    bms = BMS(generate_ble_device())
    info = await bms.device_info()
    assert info.get("model") == "LR359V13_N031x60A"
    assert info.get("serial_number") == "AEJCBH10AMB11002"
    await bms.disconnect()


async def test_problems(patch_bleak_client, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test decoding of alarm, protection and fault words."""
    pack: bytearray = bytearray(_PROTO_DEFS[0x1E])
    pack[6 + 26 : 6 + 28] = b"\x01\x00"  # alarm: cell overvoltage
    pack[6 + 30 : 6 + 32] = b"\x10\x00"  # protection: discharge overcurrent
    pack[6 + 34 : 6 + 36] = b"\x04\x00"  # fault: EEPROM
    monkeypatch.setattr(MockLulisBleakClient, "PACK", _with_checksum(bytes(pack)))
    patch_bleak_client(MockLulisBleakClient)

    bms = BMS(generate_ble_device())
    result: BMSSample = await bms.update()
    assert result.get("problem")
    assert {(p.kind, p.level) for p in result.get("problems", [])} == {
        (PT.CELL_OV, Severity.WARN),
        (PT.DISCHARGE_OC, Severity.PROTECT),
        (PT.OTHER, Severity.FAULT),
    }
    await bms.disconnect()


async def test_balancer(patch_bleak_client, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that the balance bitmap is decoded."""
    cells: bytearray = bytearray(_PROTO_DEFS[0x20])
    cells[8:11] = b"\x05\x00\x00"  # cells 1 and 3 balancing
    monkeypatch.setitem(_PROTO_DEFS, 0x20, _with_checksum(bytes(cells)))
    patch_bleak_client(MockLulisBleakClient)

    bms = BMS(generate_ble_device())
    result: BMSSample = await bms.update()
    assert result.get("balancing_cells") == 0x5
    await bms.disconnect()


async def test_limits(patch_bleak_client) -> None:
    """Test decoding of the recorded protection threshold payloads."""
    patch_bleak_client(MockLulisBleakClient)
    bms = BMS(generate_ble_device())
    assert await bms.limits() == _LIMIT_DEFS
    await bms.disconnect()


async def test_limits_incomplete(patch_bleak_client, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that a threshold response missing its trailing marker raises a data error."""
    payload: bytes = _PROTO_DEFS[0x28][6:20]
    frame: bytes = b"\x3b\x7e\x01\x01\x28\x0e" + payload
    monkeypatch.setitem(_PROTO_DEFS, 0x28, frame + bytes([sum(frame) & 0xFF]))
    patch_bleak_client(MockLulisBleakClient)
    bms = BMS(generate_ble_device())
    with pytest.raises(BMSDataError):
        await bms.limits()
    await bms.disconnect()


@pytest.mark.parametrize(
    "garbage",
    [
        b"\x00\x01\x02",
        _PROTO_DEFS[0x1E][:-1] + b"\x00",
    ],
    ids=["no_header", "bad_checksum"],
)
async def test_invalid_frame(
    patch_bleak_client, monkeypatch: pytest.MonkeyPatch, garbage: bytes
) -> None:
    """Test that invalid data is ignored, a valid frame behind it is decoded."""
    patch_bleak_client(MockLulisBleakClient)
    monkeypatch.setattr(MockLulisBleakClient, "PACK", garbage + _PROTO_DEFS[0x1E])

    bms = BMS(generate_ble_device())
    assert await bms.update() == _RESULT_DEFS
    await bms.disconnect()


def test_short_frame() -> None:
    """Test that an incomplete frame does not signal completion."""
    bms = BMS(generate_ble_device())
    bms._exp_cmd = 0x1E
    bms._notification_handler(None, bytearray(b"\x3b\x7e\x01"))  # type: ignore[arg-type]
    bms._notification_handler(None, bytearray(_PROTO_DEFS[0x1E][3:20]))  # type: ignore[arg-type]
    assert not bms._msg_event.is_set()


def test_unexpected_cmd() -> None:
    """Test that a reply to another command does not signal completion."""
    bms = BMS(generate_ble_device())
    bms._exp_cmd = 0x1F
    bms._notification_handler(None, bytearray(_PROTO_DEFS[0x1E]))  # type: ignore[arg-type]
    assert not bms._msg_event.is_set()


@pytest.mark.parametrize("cmd", range(0x32, 0x39), ids=lambda cmd: f"cmd_{cmd:02x}")
def test_additional_threshold_frames(cmd: int) -> None:
    """Test that recorded threshold frames are valid responses."""
    frame: bytes = _PROTO_DEFS[cmd]
    bms = BMS(generate_ble_device())
    bms._exp_cmd = cmd
    bms._notification_handler(None, bytearray(frame))  # type: ignore[arg-type]
    assert bms._msg_event.is_set()
    assert bms._msg[cmd] == frame[6:-1]
