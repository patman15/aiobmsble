"""Test the LiTime smart shunt implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import ClassVar, Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.service import BleakGATTService
from bleak.uuids import normalize_uuid_str
import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor, TSKind
from aiobmsble.bms.litime_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests, verify_device_info

# frames recorded from the vendor app, replies to the commands 0xFB, 0xFC, ... (argument 0x01)
_PROTO_DEFS: Final[dict[int, bytes]] = {
    0xFB: (  # 13.29 V, 100 %
        b"\xfb\x01\x00\x00\x05\x31\x00\x00\x00\x00\x00\x19\x00\x00\x4e\x20"
        b"\x00\x00\x04\x25\x39\x00\x64\x00"
    ),
    0xFC: (
        b"\xfc\x01\x05\x30\x05\xb5\x00\x00\x00\x00\x00\x1e\x3e\x00\x00\x00"
        b"\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00"
        b"\x17\x00\x00\x32\xcf\x00\x00\x00\x00"
    ),
    0xF8: (  # serial number SQLRB500A-BNN-C221437R-000R
        b"\xf8\x01\x04\xd2\x53\x51\x4c\x52\x42\x35\x30\x30\x41\x2d\x42\x4e"
        b"\x4e\x2d\x43\x32\x32\x31\x34\x33\x37\x52\x2d\x30\x30\x30\x52"
    ),
    0xFE: (
        b"\xfe\x01\x00\xc8\x00\x92\x00\x78\x00\x93\x00\x7b\x00\x90\x00\x6c"
        b"\x05\x0a\x37\x02\x0a\x0a\x01\xf4\x00\xc8\x00\xc8\x00\x00\x03\x01"
    ),
    0xF6: b"\xf6\x01" + b"\x00" * 96,
    0xF4: b"\xf4\x01" + b"\x00" * 12 + b"\x01" + b"\x00" * 107,
}

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 13.29,
    "current": 0.0,  # reference frame is idle: pos 2-3 are 0x0000
    "battery_charging": False,  # reference frame: pos 21 is 0
    "battery_level": 100,
    "cycle_charge": 20.0,
    "design_capacity": 20,
    "cycle_energy": 265.8,
    "temperatures": [TempSensor(37, TSKind.AMBIENT)],
    "power": 0.0,
    "problem": False,
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockLiTimeBleakClient(MockBleakClient):
    """Emulate a LiTime smart shunt BleakClient."""

    _FRAMES: ClassVar[dict[int, bytes]] = _PROTO_DEFS
    _CHUNK: ClassVar[int] = 128  # maximum notification size (MTU 131)
    _PREFIX: ClassVar[bytes] = b""  # data sent before each reply

    def __init__(self, *args, **kwargs) -> None:
        """Initialize the mock and record the commands."""
        super().__init__(*args, **kwargs)
        self.commands: list[bytes] = []

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)
        assert self._notify_callback is not None
        assert normalize_uuid_str(str(char_specifier)) == normalize_uuid_str("ffe2")

        cmd: bytes = bytes(data)
        self.commands.append(cmd)
        assert len(cmd) == 2, "unexpected command length"
        assert cmd[1] == 0x01, "unexpected command argument"

        reply: bytes = self._PREFIX + self._FRAMES[cmd[0]]
        for pos in range(0, len(reply), self._CHUNK):
            self._notify_callback(
                "MockLiTimeBleakClient", bytearray(reply[pos : pos + self._CHUNK])
            )


def _bms_with_char() -> tuple[BMS, BleakGATTCharacteristic]:
    """Return a BMS and the RX characteristic for direct handler calls."""
    return (
        BMS(generate_ble_device()),
        BleakGATTCharacteristic(
            None, 1, "ffe1", ["notify"], lambda: 512, BleakGATTService(None, 0, "ffe0")
        ),
    )


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test LiTime smart shunt data update."""

    patch_bleak_client(MockLiTimeBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        (
            (
                b"\xfb\x01\x01\x12\x05\x29\x00\x00\x00\x00\x00\x40\x00\x00\x4e\x03"
                b"\x00\x00\x15\x66\x3c\x00\x63\x00"
            ),
            {
                "voltage": 13.21,
                "current": -2.74,
                "battery_charging": False,
                "battery_level": 99,
                "cycle_charge": 19.971,
                "cycle_energy": 263.817,
                "power": -36.195,
                "runtime": 26239,
            },
        ),
        (
            (
                b"\xfb\x01\x05\xf5\x05\x5f\x00\x00\x00\x00\x00\x43\x00\x00\x4e\x20"
                b"\x00\x00\x15\x68\x3c\x01\x64\x00"
            ),
            {
                "voltage": 13.75,
                "current": 15.25,
                "battery_charging": True,
                "battery_level": 100,
                "cycle_charge": 20.0,
                "cycle_energy": 275.0,
                "power": 209.688,
            },
        ),
    ],
    ids=["discharging", "charging"],
)
async def test_current_direction(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, frame: bytes, expected: BMSSample
) -> None:
    """Test recorded frames while discharging and charging."""

    monkeypatch.setattr(MockLiTimeBleakClient, "_FRAMES", _PROTO_DEFS | {0xFB: frame})
    patch_bleak_client(MockLiTimeBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == expected | {
        "design_capacity": 20,
        "temperatures": [TempSensor(40, TSKind.AMBIENT)],  # as shown by the vendor app
        "problem": False,
    }

    await bms.disconnect()


async def test_update_queries_all_commands(patch_bleak_client) -> None:
    """Test that every known command is requested, the SN only for the device info."""

    patch_bleak_client(MockLiTimeBleakClient)

    bms = BMS(generate_ble_device())
    await bms.update()
    assert isinstance(bms._client, MockLiTimeBleakClient)
    assert bms._client.commands == [bytes([cmd, 0x01]) for cmd in (0xFB, 0xFC, 0xFE, 0xF6, 0xF4)]

    await bms.disconnect()


async def test_device_info(patch_bleak_client) -> None:
    """Test that the serial number is read from the 0xF8 command."""

    await verify_device_info(
        patch_bleak_client,
        MockLiTimeBleakClient,
        BMS,
        {"serial_number": "SQLRB500A-BNN-C221437R-000R"},
    )


@pytest.mark.parametrize("chunk", [1, 7, 20, 100, 128], ids=lambda chunk: f"{chunk}_bytes")
async def test_fragmented_notifications(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, chunk: int
) -> None:
    """Test replies that are split over several notifications."""

    monkeypatch.setattr(MockLiTimeBleakClient, "_CHUNK", chunk)
    patch_bleak_client(MockLiTimeBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == _RESULT_DEFS

    await bms.disconnect()


async def test_concatenated_replies() -> None:
    """Test replies sharing a notification, as seen when the app sends commands in a row."""

    bms, char = _bms_with_char()
    stream: Final[bytes] = _PROTO_DEFS[0xF4] + _PROTO_DEFS[0xFC]  # 128 byte notification limit
    bms._exp_cmd = 0xFC

    bms._notification_handler(char, bytearray(stream[:128]))
    assert bms._msg == {0xF4: _PROTO_DEFS[0xF4]}
    assert not bms._msg_event.is_set(), "reply to a different command must not complete"

    bms._notification_handler(char, bytearray(stream[128:]))
    assert bms._msg == {0xF4: _PROTO_DEFS[0xF4], 0xFC: _PROTO_DEFS[0xFC]}
    assert bms._msg_event.is_set()
    assert not bms._frame

    await bms.disconnect()


async def test_resync_after_garbage(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test that bytes without a valid header in front of a reply are discarded."""

    monkeypatch.setattr(MockLiTimeBleakClient, "_PREFIX", b"\x00\xfb\x07\xfa")
    patch_bleak_client(MockLiTimeBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == _RESULT_DEFS

    await bms.disconnect()


@pytest.mark.parametrize(
    "wrong_response",
    [
        b"\x00" + _PROTO_DEFS[0xFB][1:],
        _PROTO_DEFS[0xFB][:1] + b"\x02" + _PROTO_DEFS[0xFB][2:],
        b"\xfa" + _PROTO_DEFS[0xFB][1:],
        _PROTO_DEFS[0xFB][:-1],
        _PROTO_DEFS[0xFC],
        b"\xfb",
    ],
    ids=[
        "wrong_SOF",
        "wrong_argument",
        "unknown_command",
        "too_short",
        "other_reply",
        "single_byte",
    ],
)
async def test_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    wrong_response: bytes,
) -> None:
    """Test data update with BMS returning invalid data for the live data request."""

    patch_bms_timeout()
    monkeypatch.setattr(MockLiTimeBleakClient, "_FRAMES", _PROTO_DEFS | {0xFB: wrong_response})
    patch_bleak_client(MockLiTimeBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


def test_cmd() -> None:
    """Test the command assembly."""

    assert BMS._cmd(0xFB) == b"\xfb\x01"
    assert BMS._cmd(0xF8) == b"\xf8\x01"
    with pytest.raises(ValueError, match="unsupported command: 0"):
        BMS._cmd(0x00)
