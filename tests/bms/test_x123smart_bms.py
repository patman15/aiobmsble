r"""Test the 123\\SmartBMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from collections.abc import Buffer, Callable, Iterable
from typing import Any, Final, cast
from uuid import UUID

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
import pytest

from aiobmsble import (
    BMSConfig,
    BMSProblem,
    BMSSample,
    Limit,
    PrbType,
    Severity,
    TempSensor as TS,
    Threshold,
    TSKind,
)
from aiobmsble.bms.x123smart_bms import BMS
from aiobmsble.exceptions import BMSAuthError, BMSCommandRejectedError, BMSDataError
from aiobmsble.plugin import BMSDp
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

# one full data cycle of a 4s pack (4 cells @ 3.5 V, 24.0 C, SoC 100 %)
_PROTO_DEFS: Final[bytes] = (
    b"U_0AF0_+0014_+0014_+000A\r"  # pack 14.0 V, current 1.0 A
    b"C_01_04_2BC_12C_03_30\r"  # cell 1: 3.5 V, 24.0 C
    b"C_02_04_2BC_12C_03_30\r"
    b"C_03_04_2BC_12C_03_30\r"
    b"C_04_04_2BC_12C_03_30\r"
    b"E_000000_000000_000000_64\r"  # SoC 100 %
    b"H_5F_08E8_08FC_63_0005E9_0005DE\r"  # health 95 % (not recorded)
)
_MISSING_CELL_DEFS: Final[bytes] = _PROTO_DEFS.replace(b"C_02_04_2BC_12C_03_30\r", b"")

# settings reply: V-min 2.90 V, V-max 3.70 V, T-min charge 0 C, T-max 55 C,
# balance 3.50 V (unused), T-min discharge -20 C
_SETTINGS_DEFS: Final[bytes] = b"0244_02E4_0114_014B_14_0A_0100_D9\r"

_RESULT_DEFS: Final[BMSSample] = {
    "charge_mosfet": True,
    "discharge_mosfet": True,
    "problem_code": 0,
    "voltage": 14.0,
    "current": 1.0,
    "battery_level": 100,
    "battery_health": 95,
    "cell_count": 4,
    "cell_voltages": [3.5, 3.5, 3.5, 3.5],
    "temperatures": [TS(24.0, TSKind.CELL)] * 4,
    "delta_cell_voltage": 0.0,
    "power": 14.0,
    "battery_charging": True,
    "problem": False,
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class Mock123SmartBleakClient(MockBleakClient):
    r"""Emulate a 123\\SmartBMS gen3 BleakClient (Nordic UART, ping-driven stream)."""

    SECRET: Final[str] = "1234"
    REQUIRE_PASS: bool = False  # if True, streaming requires a valid PIN first
    FRAME: bytes = _PROTO_DEFS
    SETTINGS: bytes = _SETTINGS_DEFS
    DISABLE_E_RESP: Final[bool] = False  # if True, E! command returns NA instead of OK
    _tasks: set[asyncio.Task[None]] = set()

    def __init__(
        self,
        address_or_ble_device: BLEDevice,
        disconnected_callback: Callable[[BleakClient], None] | None,
        services: Iterable[str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize MockBleakClient."""
        super().__init__(address_or_ble_device, disconnected_callback, services, **kwargs)
        self._services = ["6e400001-b5a3-f393-e0a9-e50e24dcca9e"]
        self._stream: bool = False
        self._authorized: bool = not self.REQUIRE_PASS

    def _reply(self, data: bytes) -> bytes:
        """Return the notification payload for a given write."""
        result: bytes = b""

        if data == b"$":
            result = self.FRAME if self._authorized and self._stream else b""

        elif data.startswith(b"PW") and data.endswith(b"!\r"):
            if data[2:-2].decode("ascii") == self.SECRET:
                self._authorized = True
                result = b"OK\r"
            else:
                result = b"NA\r"

        elif data in (b"E!\r", b"D!\r", b"V@\r"):
            if not self._authorized:
                result = b"NA\r"
            elif data == b"E!\r" and not self.DISABLE_E_RESP:
                self._stream = True
                result = b"OK\r"
            elif data == b"D!\r":
                self._stream = False
                result = b"OK\r"
            elif data == b"V@\r":
                result = b"3235_03_05_03_DBB_C0\r"
        elif data == b"S2@\r":
            result = self.SETTINGS

        return result

    async def _send(self, data: bytes) -> None:
        assert self._notify_callback, "write before notifications enabled"
        if payload := self._reply(data):
            self._notify_callback(BMS.GATT.rx, bytearray(payload))
        await asyncio.sleep(0)

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT and push the emulated response."""
        task: asyncio.Task[None] = asyncio.create_task(self._send(bytes(data)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def disconnect(self) -> None:
        """Mock disconnect, awaiting pending notifications."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        await super().disconnect()


@pytest.fixture(autouse=True)
def _fast_timings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Speed up ping/warm-up/cycle timings for tests."""
    monkeypatch.setattr(BMS, "_ALIVE_INTERVAL", 0.001)


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    r"""Test 123\\SmartBMS data update."""
    patch_bleak_client(Mock123SmartBleakClient)

    bms = BMS(
        generate_ble_device(),
        config=BMSConfig(keep_alive=keep_alive_fixture, secret=Mock123SmartBleakClient.SECRET),
    )

    assert await bms.update() == _RESULT_DEFS
    await asyncio.sleep(bms._ALIVE_INTERVAL or 0)  # wait for keep-alive ping to be sent
    await bms.update()  # second query to cover already-connected path
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize("secret", ["1234", "0000", ""], ids=["correct", "wrong", "missing"])
async def test_update_secret(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, secret: str
) -> None:
    """Test that a wrong or missing PIN raises during connect."""
    monkeypatch.setattr(Mock123SmartBleakClient, "REQUIRE_PASS", True)
    patch_bleak_client(Mock123SmartBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(secret=secret))
    if secret == Mock123SmartBleakClient.SECRET:
        assert await bms.update() == _RESULT_DEFS
    else:
        with pytest.raises(BMSAuthError):
            await bms.update()

    await bms.disconnect()


async def test_limits(patch_bleak_client) -> None:
    """Test that the BMS returns the protection thresholds from the S2@ reply."""
    patch_bleak_client(Mock123SmartBleakClient)
    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=False))
    assert await bms.limits() == {
        Limit.CELL_UVP: Threshold(trip=2.9),
        Limit.CELL_OVP: Threshold(trip=3.7),
        Limit.CHARGE_UTP: Threshold(trip=0.0),
        Limit.CHARGE_OTP: Threshold(trip=55.0),
        Limit.DISCHARGE_OTP: Threshold(trip=55.0),
        Limit.DISCHARGE_UTP: Threshold(trip=-20.0),
    }
    assert not bms.is_connected


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (b"0244_02E4_0114_014B_14_0A_0100_D9\r", 6),  # complete reply
        (b"0244_02E4_0114_014B_14_0A_18\r", 5),  # older firmware, no discharge T-min
    ],
    ids=["full", "short"],
)
async def test_limits_partial(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, settings: bytes, expected: int
) -> None:
    """Test that thresholds are decoded from shorter S2@ replies (older firmware)."""
    monkeypatch.setattr(Mock123SmartBleakClient, "SETTINGS", settings)
    patch_bleak_client(Mock123SmartBleakClient)
    bms = BMS(generate_ble_device())
    assert len(await bms.limits()) == expected
    assert bms.is_connected
    await bms.disconnect()


async def test_device_info(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test that the BMS returns initialized dynamic device information."""
    patch_bleak_client(Mock123SmartBleakClient)

    bms = BMS(generate_ble_device())
    assert await bms.device_info() == MockBleakClient.default_info | {"fw_version": "3.2.53"}


async def test_device_info_invalid(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test that an invalid version reply is rejected."""
    orig_reply: Final = Mock123SmartBleakClient._reply

    def _reply(self, data: bytes) -> bytes:
        return b"_A41\r" if data == b"V@\r" else orig_reply(self, data)

    monkeypatch.setattr(Mock123SmartBleakClient, "_reply", _reply)
    patch_bleak_client(Mock123SmartBleakClient)

    bms = BMS(generate_ble_device())
    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        await bms.device_info()

    await bms.disconnect()


async def test_cmd_reply_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that a command without reply line is treated as rejected."""

    async def _no_reply(*_args, **_kwargs) -> None:
        """Return as if the event was set by streamed data only."""

    bms = BMS(generate_ble_device())
    monkeypatch.setattr(bms, "_await_msg", _no_reply)

    with pytest.raises(BMSCommandRejectedError, match=r"Command rejected \(no reply\)\."):
        await bms._cmd_expect_ok(b"E!")


@pytest.mark.parametrize(
    "line",
    [b"C_0X_04_2BC_12C_03_30\r", b"C_01_X4_2BC_12C_03_30\r", b"C_-9_04_2BC_12C_03_30\r"],
    ids=["cell_index", "cell_count", "negative_index"],
)
async def test_invalid_cell_line(line: bytes) -> None:
    """Test that cell lines with non-numeric index or count are ignored."""

    bms = BMS(generate_ble_device())
    bms._notification_handler(cast("BleakGATTCharacteristic", None), bytearray(line))

    assert not bms._msg


def test_parse_cells_missing_cell() -> None:
    """Test that parsing fails deterministically when a cell reply is missing."""
    with pytest.raises(BMSDataError):
        BMS._parse_cells({}, cells=1)


@pytest.mark.parametrize(
    ("wrong_response", "expected_exc"),
    [
        (b"", TimeoutError),
        (b"\r", TimeoutError),
        (b"U\r", TimeoutError),
        (b"A\x00", TimeoutError),
        (b"A\r", TimeoutError),
        (b"X" + _PROTO_DEFS[1:], ValueError),
        (b"U." + _PROTO_DEFS[2:], ValueError),
        (_PROTO_DEFS[:18] + _PROTO_DEFS[24:], ValueError),
        (_MISSING_CELL_DEFS, ValueError),
    ],
    ids=[
        "empty",
        "empty_line",
        "minimal",
        "wrong_enc",
        "too_short",
        "wrong_TAG",
        "wrong_fmt",
        "invalid_fmt",
        "missing_cell",
    ],
)
async def test_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    wrong_response: bytes,
    expected_exc: type[Exception],
) -> None:
    r"""Test 123\\SmartBMS data update with invalid data."""

    monkeypatch.setattr(Mock123SmartBleakClient, "FRAME", wrong_response)
    patch_bms_timeout("x123smart_bms")
    patch_bleak_client(Mock123SmartBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(secret=Mock123SmartBleakClient.SECRET))

    result: BMSSample = {}
    with pytest.raises(expected_exc):
        result = await bms.update()

    assert not result
    await bms.disconnect()


async def test_no_cmd_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bms_timeout,
    patch_bleak_client,
) -> None:
    r"""Test 123\\SmartBMS does not crash if command is ignored."""

    patch_bms_timeout()
    monkeypatch.setattr(Mock123SmartBleakClient, "DISABLE_E_RESP", True)
    patch_bleak_client(Mock123SmartBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(secret=Mock123SmartBleakClient.SECRET))

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


_VOLT_FAULT = BMSProblem(PrbType.SENSOR_FAILURE, Severity.FAULT, "Overall voltage")
_VOLT_FAULT_SAMPLE = BMSSample(voltage=0, power=0, problem=True, problems=[_VOLT_FAULT])


@pytest.mark.parametrize(
    ("wrong_response", "result"),
    [
        (b"U_XXXX" + _PROTO_DEFS[6:], _VOLT_FAULT_SAMPLE),
        (b"U_123X" + _PROTO_DEFS[6:], _VOLT_FAULT_SAMPLE),
        (b"U_" + _PROTO_DEFS[6:], _VOLT_FAULT_SAMPLE),
        (
            b"U_" + b"F" * 400 + _PROTO_DEFS[6:],
            _VOLT_FAULT_SAMPLE,
        ),
        (_PROTO_DEFS[:43] + _PROTO_DEFS[46:], BMSSample()),
    ],
    ids=["no_number", "inv_hex", "empty", "too_long", "short_cell"],
)
async def test_number_range(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    wrong_response: bytes,
    result: BMSSample,
) -> None:
    r"""Test 123\\SmartBMS data update with invalid data."""

    monkeypatch.setattr(Mock123SmartBleakClient, "FRAME", wrong_response)
    patch_bleak_client(Mock123SmartBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(secret=Mock123SmartBleakClient.SECRET))

    assert await bms.update() == _RESULT_DEFS | result

    await bms.disconnect()


async def test_msg_too_short(
    monkeypatch: pytest.MonkeyPatch,
    patch_bms_timeout,
    patch_bleak_client,
) -> None:
    r"""Test 123\\SmartBMS does not crash if a field is outside the message length."""

    patch_bms_timeout("x123smart_bms")
    patch_bleak_client(Mock123SmartBleakClient)
    monkeypatch.setattr(  # index 5 is longer than the "E" message, so it will be skipped
        BMS, "_FIELDS", (*BMS._FIELDS, BMSDp("heater", 5, 1, False, idx=ord("E") << 8))
    )
    bms = BMS(generate_ble_device(), config=BMSConfig(secret=Mock123SmartBleakClient.SECRET))

    assert "heater" not in await bms.update()

    await bms.disconnect()
