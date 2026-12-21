"""Test the Seplos BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.exc import BleakError
from bleak.uuids import normalize_uuid_str
import pytest

from aiobmsble import (
    BMSConfig,
    BMSSample,
    Limit,
    PackSample,
    PrbType,
    TempSensor as TS,
    Threshold,
    TSKind,
)
from aiobmsble.bms.seplos_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_FRAME_SIZE = 27  # ATT maximum is 512, minimal 27

CHAR_UUID = "fff1"
_RESULT_DEFS: BMSSample = {
    "voltage": 52.34,
    "current": -6.7,
    "cycle_charge": 134.12,
    "design_capacity": 280,
    "pack_count": 2,  # last packet does not report data!
    "cycles": 9,
    "battery_level": 47.9,
    "battery_health": 99.9,
    "problem_code": 0,
    "problems": [],
    "discharge_mosfet": True,
    "charge_mosfet": True,
    "heater": False,
    "balancer": False,
    "packs": [
        PackSample(
            voltage=52.34,
            current=-7.2,
            cycle_charge=134.12,
            design_capacity=280,
            battery_level=47.9,
            battery_health=99.9,
            cycles=9,
            cell_voltages=[
                3.272,
                3.272,
                3.272,
                3.271,
                3.271,
                3.271,
                3.271,
                3.27,
                3.27,
                3.271,
                3.271,
                3.271,
                3.271,
                3.272,
                3.272,
                3.272,
            ],
            temperatures=(
                [TS(v, TSKind.CELL) for v in (25.0, 23.8, 23.9, 24.9)]
                + [TS(28.1, TSKind.AMBIENT), TS(26.6, TSKind.MOSFET)]
            ),
            cell_count=16,
            delta_cell_voltage=0.002,
            cycle_energy=7019.841,
            power=-376.848,
        ),
        PackSample(
            voltage=52.35,
            current=-7.19,
            cycle_charge=134.12,
            design_capacity=280,
            battery_level=48.0,
            battery_health=99.9,
            cycles=10,
            cell_voltages=[
                3.528,
                3.528,
                3.528,
                3.527,
                3.527,
                3.527,
                3.527,
                3.526,
                3.526,
                3.527,
                3.527,
                3.527,
                3.527,
                3.528,
                3.528,
                3.529,
            ],
            temperatures=(
                [TS(v, TSKind.CELL) for v in (25.0, 23.8, 23.9, 24.9)]
                + [TS(28.1, TSKind.AMBIENT), TS(26.6, TSKind.MOSFET)]
            ),
            delta_cell_voltage=0.003,
            cell_count=16,
            cycle_energy=7021.182,
            power=-376.397,
        ),
    ],
    "cell_count": 16,
    "cycle_energy": 14041.023,
    "delta_cell_voltage": 0.003,
    "battery_charging": False,
    "power": -350.678,
    "runtime": 72064,
    "problem": False,
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockSeplosBleakClient(MockBleakClient):
    """Emulate a Seplos BMS BleakClient."""

    PKT_FRAME = 0x5  # header(3) + crc(2)
    RESP: dict[str, bytes] = {
        "EIA": (
            b"\x00\x04\x34\x14\x72\x00\x00\xff\xbd\xff\xff\x34\x64\x00\x00\x6d\x60\x00\x00\x00\xd5"
            b"\x00\x00\x6d\x60\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07\x08\x00\x00\x07\x08\x00"
            b"\x00\x02\x40\x01\xd0\x00\x02\x00\x09\x01\xdf\x03\xe7\xb3\x36"  # A3F6
        ),
        "EIB": (
            b"\x00\x04\x2c\x0c\xc9\x0c\xc6\x00\x02\x00\x07\x14\x72\x14\x72\x00\x00\x00\x00\x00\xfa"
            b"\x00\xee\x00\xf4\x00\x00\x00\x01\x01\xdf\x01\xdf\x00\x09\x03\xe7\x01\x0a\x01\x0a\x01"
            b"\x0a\x00\x00\x00\x00\x57\x96"
        ),
        "EIC": (
            b"\x00\x01\x0a\x01\x00\x00\x00\x00\x00\x00\x03\x00\x00\x7e\x35"
        ),  # discharge, dis/charge-FET on, no alarm
        # recorded SPA replies (registers 0x1300 and 0x1335)
        "SPA1300": (
            b"\x00\x04\x6a\x00\x04\x00\x10\x15\x68\x15\xe0\x15\x7c\x16\x80\x12\xc0\x12\x20\x12\xc0"
            b"\x10\xe0\x0d\x48\x0d\xac\x0d\x48\x0e\x10\x0c\x1c\x0b\x54\x0c\x1c\x0a\x8c\x07\xd0\x03"
            b"\xe8\x01\xf4\x00\xcb\x00\xcd\x00\xd2\x00\x64\x01\x2c\x01\x2c\xff\x35\xff\x33\xff\x2e"
            b"\x00\x64\xfe\xa2\x01\x2c\xfe\xd4\x00\x6a\x02\x58\x00\x05\x0b\xb8\x00\xcd\x00\x0a\x0d"
            b"\xac\x0d\x48\x05\xdc\x03\xe8\x03\x20\x00\xc8\x00\x1e\x0c\x81\x0c\x9f\x0c\x9f\x0c\xd1"
            b"\x0a\xdd\x0a\xbf\x71\xbc"
        ),
        "SPA1335": (
            b"\x00\x04\x6a\x0a\xab\x0a\x47\x0c\x9f\x0c\xd1\x0c\xd1\x0d\x03\x0a\xc9\x0a\x47\x0a\xab"
            b"\x0a\x15\x0c\x81\x0c\x9f\x0c\xd1\x0d\x03\x0a\xc9\x0a\xab\x0a\xab\x0a\x47\x0d\xfd\x0e"
            b"\x61\x0d\xfd\x0e\xf7\x0b\x0f\x0a\xab\x0c\x9f\x0a\xab\x00\x0a\x0d\x48\x00\x0f\x00\x05"
            b"\x03\xc0\x00\x96\x00\x64\x00\x46\x00\x32\x6d\x60\x6d\x60\x34\x64\x00\x30\x00\x3c\x00"
            b"\xf0\x00\x0a\x00\x07\x00\x00\x00\x0d\x00\x00\x01\xf4\x01\x2c\x16\x80\x00\xb4\xff\x4c"
            b"\x00\x05\x00\x08\x39\x20"
        ),
        "EIX": (  # Note: unknown to the BMS implementation, just for testing
            b"\x00\x04\x20\x14\x72\xfd\x30\x34\x64\x6d\x60\x00\xd5\x01\xdf\x03\xe7\x00\x09\x0c\xc7"
            b"\x0b\x9f\x0c\xc8\x0c\xc6\x0b\xa5\x0b\x99\x00\x00\x00\xb4\x62\xb0"
        ),
        "PIA1": (
            b"\x01\x04\x22\x14\x72\xfd\x30\x34\x64\x6d\x60\x00\xd5\x01\xdf\x03\xe7\x00\x09\x0c\xc7"
            b"\x0b\x9f\x0c\xc8\x0c\xc6\x0b\xa5\x0b\x99\x00\x00\x00\xb4\x00\xb4\x6f\xf3"
        ),
        "PIA2": (
            b"\x02\x04\x22\x14\x73\xfd\x31\x34\x64\x6d\x60\x00\xd5\x01\xe0\x03\xe7\x00\x0a\x0c\xc7"
            b"\x0b\x9f\x0c\xc8\x0c\xc6\x0b\xa5\x0b\x99\x00\x00\x00\xb4\x00\xb4\xa6\xe2"
        ),
        "PIB1": (
            b"\x01\x04\x34\x0c\xc8\x0c\xc8\x0c\xc8\x0c\xc7\x0c\xc7\x0c\xc7\x0c\xc7\x0c\xc6\x0c\xc6"
            b"\x0c\xc7\x0c\xc7\x0c\xc7\x0c\xc7\x0c\xc8\x0c\xc8\x0c\xc8\x0b\xa5\x0b\x99\x0b\x9a\x0b"
            b"\xa4\x0a\xab\x0a\xab\x0a\xab\x0a\xab\x0b\xc4\x0b\xb5\x97\x1f"
        ),
        "PIB2": (
            b"\x02\x04\x34\x0d\xc8\x0d\xc8\x0d\xc8\x0d\xc7\x0d\xc7\x0d\xc7\x0d\xc7\x0d\xc6\x0d\xc6"
            b"\x0d\xc7\x0d\xc7\x0d\xc7\x0d\xc7\x0d\xc8\x0d\xc8\x0d\xc9\x0b\xa5\x0b\x99\x0b\x9a\x0b"
            b"\xa4\x0a\xab\x0a\xab\x0a\xab\x0a\xab\x0b\xc4\x0b\xb5\x53\xf1"
        ),
        "PIB3": (  # Note: incorrect answer for testing battery packet count mismatch
            b"\x02\x04\x34"
        )
        + bytes(54),
    }

    def _crc16(self, data: bytes | bytearray) -> int:
        """Calculate CRC-16-CCITT XMODEM (ModBus)."""

        crc: int = 0xFFFF
        for i in data:
            crc ^= i & 0xFF
            for _ in range(8):
                crc = (crc >> 1) ^ 0xA001 if crc % 2 else (crc >> 1)
        return ((0xFF00 & crc) >> 8) | ((crc & 0xFF) << 8)

    def _response(self, data: Buffer) -> bytes:

        req = bytes(data)

        assert int.from_bytes(req[-2:]) == self._crc16(req[:-2])  # check CRC of request
        assert req[1] in [0x01, 0x04]  # check if read command

        device, start, length = (
            req[0],
            int.from_bytes(req[2:4], byteorder="big"),
            int.from_bytes(req[4:6], byteorder="big") * (2 if req[1] == 0x4 else 0.125)
            + self.PKT_FRAME,
        )

        if device == 0x00:  # EMS device
            if start in (0x1300, 0x1335):  # system parameter (SPA) blocks
                return self.RESP[f"SPA{start:04X}"]
            if start in (0x2000, 0x2100, 0x2200):
                key = {0x2000: "EIA", 0x2100: "EIB", 0x2200: "EIC"}[start]
                assert length == len(self.RESP[key])
                return self.RESP[key]
        if device and device <= 0x10:  # BMS battery packs
            if start == 0x1000:
                assert length == len(self.RESP[f"PIA{device}"])
                return self.RESP[f"PIA{device}"]
            if start == 0x1100:
                assert length == len(self.RESP[f"PIB{device}"])
                return self.RESP[f"PIB{device}"]

        return b""

    async def send_frag_response(
        self,
        data: Buffer,
        _response: bool | None = None,
    ) -> None:
        """Send fragmented response."""

        assert self._notify_callback, "write to characteristics but notification not enabled"

        resp: bytes = self._response(data)
        for notify_data in [
            resp[i : min(len(resp), i + BT_FRAME_SIZE)] for i in range(0, len(resp), BT_FRAME_SIZE)
        ]:
            self._notify_callback("MockSeplosBleakClient", bytearray(notify_data))

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""

        assert self._notify_callback, "write to characteristics but notification not enabled"
        assert isinstance(char_specifier, str)
        assert normalize_uuid_str(char_specifier) == normalize_uuid_str("fff2")

        await self.send_frag_response(data)


class MockWrongCRCBleakClient(MockSeplosBleakClient):
    """Emulate a Seplos BMS BleakClient returning wrong data."""

    async def send_frag_response(
        self,
        data: Buffer,
        _response: bool | None = None,
    ) -> None:
        """Send fragmented response."""

        assert self._notify_callback, "write to characteristics but notification not enabled"

        resp: bytearray = bytearray(self._response(data))
        resp[-2:] = b"\00\00"  # make CRC invalid
        for notify_data in [
            resp[i : min(len(resp), i + BT_FRAME_SIZE)] for i in range(0, len(resp), BT_FRAME_SIZE)
        ]:
            self._notify_callback("MockInvalidBleakClient", notify_data)


class MockErrRespBleakClient(MockSeplosBleakClient):
    """Emulate a Seplos BMS BleakClient returning error message."""

    def _response(self, data: Buffer) -> bytes:
        # return error code 0x2 on read request (0x04)
        return b"\x00\x84\x02\x93\x01"

    async def disconnect(self) -> None:
        """Mock disconnect to raise BleakError."""
        raise BleakError


class MockInvalidMessageBleakClient(MockSeplosBleakClient):
    """Emulate a Seplos BMS BleakClient returning unknown message type."""

    def _response(self, data: Buffer) -> bytes:
        return self.RESP["EIX"]


class MockOversizedBleakClient(MockSeplosBleakClient):
    """Emulate a Seplos BMS BleakClient returning wrong data length."""

    async def send_frag_response(
        self,
        data: Buffer,
        _response: bool | None = None,
    ) -> None:
        """Send fragmented response and add trash to each message."""

        assert self._notify_callback, "write to characteristics but notification not enabled"

        # add garbage at the end for robustness
        resp = self._response(data) + bytearray(b"\xc0\xff\xee")

        for notify_data in [
            resp[i : min(len(resp), i + BT_FRAME_SIZE)] for i in range(0, len(resp), BT_FRAME_SIZE)
        ]:
            self._notify_callback("MockOversizedBleakClient", bytearray(notify_data))


class MockRedundantMessageBleakClient(MockSeplosBleakClient):
    """Emulate a Seplos BMS BleakClient returning incomplete set if message types."""

    patch_main: bool = False
    patch_pkg: bool = False

    def _response(self, data: Buffer) -> bytes:
        req = bytes(data)

        device: int = req[0]
        start: int = int.from_bytes(req[2:4], byteorder="big")

        if self.patch_main and device == 0x00 and start & 0xF000 == 0x2000:  # EMS device
            return self.RESP["EIA"]
        # BMS battery packs
        if self.patch_pkg and device and device <= 0x10 and start & 0xF000 == 0x1000:
            return self.RESP[f"PIA{device}"]

        return super()._response(data)


async def test_limits(patch_bleak_client) -> None:
    """Test that the BMS returns the protection thresholds from the SPA blocks."""
    patch_bleak_client(MockSeplosBleakClient)
    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=False))
    assert await bms.limits() == {
        Limit.PACK_OVP: Threshold(trip=57.6, release=55.0),
        Limit.PACK_UVP: Threshold(trip=43.2, release=48.0),
        Limit.CELL_OVP: Threshold(trip=3.6, release=3.4),
        Limit.CELL_UVP: Threshold(trip=2.7, release=3.1),
        Limit.CHARGE_OCP: Threshold(trip=210.0, release=203.0, delay=10.0),
        Limit.DISCHARGE_OCP: Threshold(trip=210.0, delay=10.0),
        Limit.CHARGE_OTP: Threshold(trip=55.0, release=50.0),
        Limit.CHARGE_UTP: Threshold(trip=-10.0, release=0.0),
        Limit.DISCHARGE_OTP: Threshold(trip=60.0, release=55.0),
        Limit.DISCHARGE_UTP: Threshold(trip=-15.0, release=0.0),
        Limit.FET_OTP: Threshold(trip=110.0, release=85.0),
    }
    assert not bms.is_connected


async def test_limits_unexpected_reply(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test that a valid but unexpected reply to a SPA request is reported as incomplete."""
    monkeypatch.setattr(
        MockSeplosBleakClient,
        "RESP",
        MockSeplosBleakClient.RESP | {"SPA1300": MockSeplosBleakClient.RESP["EIA"]},
    )
    patch_bleak_client(MockSeplosBleakClient)
    bms = BMS(generate_ble_device())

    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        await bms.limits()

    await bms.disconnect()


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Seplos BMS data update."""

    patch_bleak_client(MockSeplosBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    assert await bms.update() == _RESULT_DEFS
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_wrong_crc(patch_bleak_client, patch_bms_timeout) -> None:
    """Test data update with BMS returning invalid data (wrong CRC)."""

    patch_bms_timeout()

    patch_bleak_client(MockWrongCRCBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result

    await bms.disconnect()


async def test_error_response(patch_bleak_client, patch_bms_timeout) -> None:
    """Test data update with BMS returning error message."""

    patch_bms_timeout()

    patch_bleak_client(MockErrRespBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result

    await bms.disconnect()


async def test_oversized_response(patch_bleak_client) -> None:
    """Test data update with BMS returning oversized data, result shall still be ok."""

    patch_bleak_client(MockOversizedBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == _RESULT_DEFS

    await bms.disconnect()


async def test_invalid_message(patch_bleak_client, patch_bms_timeout) -> None:
    """Test data update with BMS returning error message."""

    patch_bms_timeout()
    patch_bleak_client(MockInvalidMessageBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result

    await bms.disconnect()


async def test_redundant_response(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, patch_bms_timeout
) -> None:
    """Test BMS update returning not full set of response frames, answering wrong types."""

    patch_bms_timeout()
    patch_bleak_client(MockRedundantMessageBleakClient)

    bms = BMS(generate_ble_device())

    monkeypatch.setattr(MockRedundantMessageBleakClient, "patch_main", True)
    monkeypatch.setattr(MockRedundantMessageBleakClient, "patch_pkg", False)

    result: BMSSample = {}
    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        result = await bms.update()

    assert not result

    monkeypatch.setattr(MockRedundantMessageBleakClient, "patch_main", False)
    monkeypatch.setattr(MockRedundantMessageBleakClient, "patch_pkg", True)

    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        result = await bms.update()

    assert not result

    await bms.disconnect()


# Alaramflags used: TB02, TB03, TB05, TB06, TB15
#          skipped: TB09, TB04, TB16, TB07, TB08
async def test_problem_response(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test data update with BMS returning invalid data (wrong CRC)."""

    problem_resp: dict[str, bytes] = MockSeplosBleakClient.RESP.copy()
    problem_resp["EIC"] = b"\x00\x01\x0a\x01\xff\xff\xff\xff\xff\xff\x03\xff\xff\x4a\x75"

    monkeypatch.setattr(MockSeplosBleakClient, "RESP", problem_resp)

    patch_bleak_client(MockSeplosBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = await bms.update()
    assert result == _RESULT_DEFS | {
        "problem": True,
        "problem_code": 0xFFFF00FF00FF0000FF,
        "problems": result.get("problems"),
    }
    kinds = {p.kind for p in result.get("problems", [])}
    assert {PrbType.CELL_OV, PrbType.SHORT_CIRCUIT, PrbType.FET_FAILURE} <= kinds
    assert {p.text for p in result.get("problems", []) if p.kind == PrbType.UNKNOWN} == {
        "Unknown problem bit 24",
        "Unknown problem bit 25",
        "Unknown problem bit 29",
        "Unknown problem bit 30",
        "Unknown problem bit 31",
        "Unknown problem bit 47",
    }

    await bms.disconnect()
