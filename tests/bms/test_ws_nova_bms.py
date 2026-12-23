"""Test the Wattstunde Nova BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final, cast
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from aiobmsble import BMSConfig, BMSSample, PrbType as PT, TempSensor as TS
from aiobmsble.bms.ws_nova_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_FRAME_SIZE = 20

_PROTO_DEFS: Final[bytes] = (
    b"\x3a\x32\x31\x37\x34\x32\x31\x32\x30\x43\x43\x32\x30\x32\x31\x32\x32\x34\x39\x33"
    b"\x38\x38\x30\x43\x31\x32\x43\x39\x35\x32\x43\x39\x35\x32\x43\x39\x39\x32\x43\x39"
    b"\x34\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32"
    b"\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32"
    b"\x30\x32\x30\x32\x30\x32\x30\x32\x30\x44\x30\x32\x32\x32\x30\x32\x30\x31\x31\x31"
    b"\x31\x31\x31\x31\x31\x33\x30\x45\x38\x41\x30\x32\x30\x32\x35\x44\x30\x35\x46\x44"
    b"\x46\x44\x46\x44\x46\x31\x32\x46\x37\x32\x30\x32\x35\x32\x34\x32\x30\x32\x35\x31"
    b"\x34\x32\x30\x32\x33\x32\x44\x36\x30\x32\x30\x32\x31\x39\x31\x32\x31\x32\x30\x32"
    b"\x33\x32\x44\x36\x30\x32\x30\x32\x31\x32\x35\x44\x30\x32\x32\x32\x36\x37\x37\x37"
    b"\x33\x36\x45\x31\x35\x31\x35\x31\x30\x31\x30\x31\x37\x31\x32\x31\x34\x31\x32\x31"
    b"\x31\x31\x31\x31\x30\x31\x39\x31\x33\x32\x30\x32\x30\x32\x30\x32\x30\x32\x30\x32"
    b"\x30\x32\x30\x32\x30\x32\x43\x33\x34\x32\x33\x32\x37\x33\x38\x41\x41\x7e"
)

_RESULT_DEFS: Final[BMSSample] = {
    "voltage": 13.015,
    "current": -1.52,
    "battery_level": 52,
    "delta_cell_voltage": 0.005,
    "power": -19.783,
    "runtime": 262537,
    "battery_charging": False,
    "cycle_charge": 110.849,
    "cycles": 5,
    "design_capacity": 200,
    "temperatures": [TS(9.0)] * 4,
    "cell_voltages": [
        3.253,
        3.253,
        3.257,
        3.252,
    ],
    "cell_count": 4,
    "cycle_energy": 1442.7,
    "heater": False,
    "problem": False,
    "problem_code": 0,
    "problems": [],
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockWSNovaBleakClient(MockBleakClient):
    """Emulate a Wattstunde Nova BMS BleakClient."""

    _RESP: bytes = _PROTO_DEFS
    _FRAME_SIZE: int = BT_FRAME_SIZE

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)
        assert self._notify_callback is not None
        if char_specifier != "fff1":
            return
        for notify_data in [
            self._RESP[i : i + self._FRAME_SIZE]
            for i in range(0, len(self._RESP), self._FRAME_SIZE)
        ]:
            self._notify_callback("MockStreamBleakClient", bytearray(notify_data))


class MockStreamBleakClient(MockWSNovaBleakClient):
    """Emulate a Wattstunde Nova BMS BleakClient sending data in stream mode."""

    _RESP_NOTIFY: bytes = _PROTO_DEFS

    async def _notify(self) -> None:
        assert self._notify_callback is not None
        for notify_data in [
            self._RESP_NOTIFY[i : i + BT_FRAME_SIZE]
            for i in range(0, len(self._RESP_NOTIFY), BT_FRAME_SIZE)
        ]:
            self._notify_callback("MockStreamBleakClient", bytearray(notify_data))


async def test_update(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, keep_alive_fixture: bool
) -> None:
    """Test Wattstunde Nova BMS data update."""

    monkeypatch.setattr(MockWSNovaBleakClient, "_RESP", _PROTO_DEFS)
    patch_bleak_client(MockWSNovaBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_stream_update(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test Wattstunde Nova BMS stream data update."""

    patch_bleak_client(MockStreamBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == _RESULT_DEFS
    assert bms._msg_event.is_set() is False, "BMS does not request fresh data"
    assert "requesting BMS data" in caplog.text

    _client: MockStreamBleakClient = cast("MockStreamBleakClient", bms._client)
    caplog.clear()
    _frame: bytearray = bytearray(_PROTO_DEFS)
    _frame[135:139] = b"2029"  # change cycles from 5 to 9
    monkeypatch.setattr(_client, "_RESP_NOTIFY", _frame)
    await _client._notify()

    # query again to see if updated streaming data is used
    assert await bms.update() == _RESULT_DEFS | {"cycles": 0x9}
    assert "requesting BMS data" not in caplog.text, "BMS did not use streaming data"

    caplog.clear()
    # do not automatically send data this time
    _frame = bytearray(_PROTO_DEFS)
    _frame[135:139] = b"2429"  # change cycles from 9 to 73
    monkeypatch.setattr(_client, "_RESP_NOTIFY", _frame)

    # query again to see if BMS recovers if no data is sent
    assert await bms.update() == _RESULT_DEFS
    assert "requesting BMS data" in caplog.text, "BMS did not use streaming data"


async def test_device_info(patch_bleak_client) -> None:
    """Test that the BMS returns initialized dynamic device information."""
    patch_bleak_client(MockWSNovaBleakClient)
    bms = BMS(generate_ble_device())
    assert await bms.device_info() == MockBleakClient.default_info | {
        "serial_number": "5500724211093",
    }


async def test_zero_padded_frame(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client
) -> None:
    """Test BMS data update with a zero padded frame tail."""

    monkeypatch.setattr(
        MockWSNovaBleakClient, "_RESP", bytearray(_PROTO_DEFS[:-1]) + bytearray(b"\x00~")
    )
    patch_bleak_client(MockWSNovaBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == _RESULT_DEFS
    await bms.disconnect()


@pytest.mark.parametrize(
    "frame_size",
    [BT_FRAME_SIZE, 236, 237],
    ids=["default", "split_before_tail", "split_after_tail"],
)
async def test_caratec_framing(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, frame_size: int
) -> None:
    """Test a shorter payload with a NUL before and three NULs after the tail."""

    # derived from the Nova frame, not a recorded Caratec frame
    monkeypatch.setattr(
        MockWSNovaBleakClient,
        "_RESP",
        _PROTO_DEFS[:-5] + _PROTO_DEFS[-3:-1] + b"\x00~\x00\x00\x00",
    )
    monkeypatch.setattr(MockWSNovaBleakClient, "_FRAME_SIZE", frame_size)
    patch_bleak_client(MockWSNovaBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == _RESULT_DEFS
    await bms.disconnect()


async def test_late_padding(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test that NULs received after a frame do not complete it again."""

    patch_bleak_client(MockStreamBleakClient)

    bms = BMS(generate_ble_device())
    assert await bms.update() == _RESULT_DEFS

    monkeypatch.setattr(MockStreamBleakClient, "_RESP_NOTIFY", bytes(3))
    await cast("MockStreamBleakClient", bms._client)._notify()

    assert not bms._msg_event.is_set()
    await bms.disconnect()


@pytest.mark.parametrize(
    ("wrong_response"),
    [
        b"",
        b":~",
        b"-" + _PROTO_DEFS[1:],
        _PROTO_DEFS[:-2] + b"#",
        b":" + _PROTO_DEFS[2:],
        b":z" + _PROTO_DEFS[2:],
        b":2175" + _PROTO_DEFS[5:],
        _PROTO_DEFS[:-1] + b"\x00~\x01",
        _PROTO_DEFS[:100] + _PROTO_DEFS[102:],
    ],
    ids=[
        "empty",
        "minimal",
        "wrong_SOF",
        "wrong_EOF",
        "wrong_length",
        "wrong_encoding",
        "wrong_type",
        "invalid_padding",
        "missing_bytes",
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
    monkeypatch.setattr(MockWSNovaBleakClient, "_RESP", wrong_response)
    patch_bleak_client(MockWSNovaBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


@pytest.mark.parametrize(
    ("problem_response", "expected", "expected_problem"),
    [
        (b"\x46\x30\x32\x34", 0x0004, [PT.PACK_OV]),
        (b"\x43\x30\x32\x38", 0x0008, [PT.PACK_UV]),
        (b"\x45\x30\x33\x30", 0x0010, [PT.CHARGE_OC]),
        (b"\x45\x30\x30\x30", 0x0020, [PT.SHORT_CIRCUIT]),
        (b"\x45\x30\x36\x30", 0x0040, [PT.DISCHARGE_OC]),
        (b"\x45\x30\x41\x30", 0x0080, [PT.DISCHARGE_OC]),
        (b"\x46\x31\x32\x30", 0x0100, [PT.CHARGE_OT]),
        (b"\x46\x32\x32\x30", 0x0200, [PT.CHARGE_UT]),
        (b"\x43\x34\x32\x30", 0x0400, [PT.DISCHARGE_OT]),
        (b"\x43\x38\x32\x30", 0x0800, [PT.DISCHARGE_UT]),
        (
            b"\x46\x32\x33\x34",
            0x0214,
            [PT.PACK_OV, PT.CHARGE_OC, PT.CHARGE_UT],
        ),
    ],
    ids=[
        "high_voltage",
        "low_voltage",
        "overcurrent_charging",
        "short_circuit",
        "overcurrent_discharging_c040",
        "overcurrent_discharging_c080",
        "high_temperature_charging",
        "low_temperature_charging",
        "high_temperature_discharging",
        "low_temperature_discharging",
        "combined",
    ],
)
async def test_problem_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    problem_response: bytes,
    expected: int,
    expected_problem: list[PT],
) -> None:
    """Test data update with BMS returning error flags."""

    _resp: bytearray = bytearray(_PROTO_DEFS)
    _resp[89:93] = problem_response
    monkeypatch.setattr(MockWSNovaBleakClient, "_RESP", _resp)

    patch_bleak_client(MockWSNovaBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = await bms.update()
    assert result | {"problems": []} == _RESULT_DEFS | {
        "problem": True,
        "problem_code": expected,
    }
    assert [problem.kind for problem in result.get("problems", [])] == expected_problem

    await bms.disconnect()
