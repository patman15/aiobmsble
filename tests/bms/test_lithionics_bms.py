"""Test the Lithionics BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from collections.abc import Awaitable, Callable
import contextlib
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS
from aiobmsble.bms.lithionics_bms import BMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import TempDp
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_FRAME_SIZE = 20

_PROTO_DEFS: Final[dict[str, bytes]] = {
    "stream": (
        b"ERROR\r\n"
        b"1399,350,350,350,349,55,48,-3,99,000000\r\n"
        b"&,1,319,006391,0136,2300,FF05,8700\r\n"
    ),
    "fixed_stream": (
        b"1,01594,0525,048,048,0,00000,000000,080,000100\r\n"
        b"&,1,0525,0525,078,2,075845,0576,3300,FF03,0000,00,327,328,328\r\n"
        b"#,1,1,0000,0000,4,25.4,27.1,329,337,333,0005,0102,329,331,337,325\r\n"
        # # frame not recorded from a real device yet
    ),
}

_RESULT_DEFS: Final[dict[str, BMSSample]] = {
    "stream": {
        "voltage": 13.99,
        "current": -3.0,
        "battery_level": 99,
        "problem_code": 0,
        "cell_count": 4,
        "cell_voltages": [3.5, 3.5, 3.5, 3.49],
        "temperatures": [TS(12.778), TS(8.889)],
        "cycle_charge": 319.0,
        "total_charge": 6391,
        "cycle_energy": 4462.81,
        "delta_cell_voltage": 0.01,
        "power": -41.97,
        "battery_charging": False,
        "runtime": 382800,
        "problem": False,
    },
    "fixed_stream": {
        "voltage": 52.5,
        "current": 0.0,
        "power": 0.0,
        "battery_level": 48,
        "battery_charging": False,
        "cycle_charge": 159.4,
        "cycle_energy": 8368.5,
        "cell_count": 4,
        "delta_cell_voltage": 0.08,
        "temperatures": [TS(26.667)],
        "problem_code": 0,
        "problem": False,
        "packs": [
            {
                "cell_count": 4,
                "temperatures": [TS(25.4), TS(27.1)],
                "delta_cell_voltage": 0.08,
                "cell_voltages": [3.29, 3.31, 3.37, 3.25],
                "voltage": 13.22,
            }
        ],
    },
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockLithionicsBleakClient(MockBleakClient):
    """Emulate a Lithionics BMS BleakClient."""

    _RESP: bytes = _PROTO_DEFS["stream"]
    _task: asyncio.Task[None] | None = None

    async def _notify(self) -> None:
        """Notify function."""
        assert self._notify_callback, "write to characteristics but notification not enabled"

        while True:
            for notify_data in [
                self._RESP[i : i + BT_FRAME_SIZE] for i in range(0, len(self._RESP), BT_FRAME_SIZE)
            ]:
                self._notify_callback("MockLithionicsBleakClient", bytearray(notify_data))
            await asyncio.sleep(0)

    async def start_notify(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        callback: Callable[[BleakGATTCharacteristic, bytearray], Awaitable[None] | None],
        **kwargs,
    ) -> None:
        """Mock start_notify."""
        await super().start_notify(char_specifier, callback)
        self._task = asyncio.create_task(self._notify(), name="send_loop")
        await asyncio.sleep(0)  # yield control to allow task to start

    async def disconnect(self) -> None:
        """Mock disconnect and wait for send task."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await super().disconnect()


@pytest.mark.parametrize("protocol_type", _PROTO_DEFS.keys())
async def test_update(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    keep_alive_fixture: bool,
    protocol_type: str,
) -> None:
    """Test Lithionics BMS data update for both stream variants."""
    monkeypatch.setattr(MockLithionicsBleakClient, "_RESP", _PROTO_DEFS[protocol_type])
    patch_bleak_client(MockLithionicsBleakClient)

    device_name = "Lithionics" if protocol_type == "stream" else "Li3-022724009"
    bms = BMS(
        generate_ble_device(name=device_name), config=BMSConfig(keep_alive=keep_alive_fixture)
    )

    assert await bms.update() == _RESULT_DEFS[protocol_type]

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize("cell_count", [True, False], ids=["correct", "wrong_cell"])
async def test_pack_info_sorted(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    cell_count: bool,
) -> None:
    """Test that pack information is returned in pack ID order."""
    pack_2: bytes = b"#,1,2,0000,0000,4,30.0,31.0,329,337,333,0005,0102,330,331,332" + (
        b",333\r\n" if cell_count else b"\r\n"
    )
    monkeypatch.setattr(
        MockLithionicsBleakClient,
        "_RESP",
        pack_2 + _PROTO_DEFS["fixed_stream"],
    )
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device(name="Li3-022724009"))
    result: BMSSample = await bms.update()

    assert result.get("packs") == [
        {
            "cell_count": 4,
            "temperatures": [TS(25.4), TS(27.1)],
            "delta_cell_voltage": 0.08,
            "cell_voltages": [3.29, 3.31, 3.37, 3.25],
            "voltage": 13.22,
        },
        {
            "cell_count": 4,
            "temperatures": [TS(30.0), TS(31.0)],
            "delta_cell_voltage": 0.08,
        }
        | (
            {
                "cell_voltages": [3.30, 3.31, 3.32, 3.33],
                "voltage": 13.26,
            }
            if cell_count
            else {}
        ),
    ]

    await bms.disconnect()


@pytest.mark.parametrize("pack_id", [b"ZZ", b"256"], ids=["non_numeric", "too_large"])
async def test_invalid_pack_id_ignored(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    caplog: pytest.LogCaptureFixture,
    pack_id: bytes,
) -> None:
    """Test that a pack line with an invalid pack ID is discarded."""
    monkeypatch.setattr(
        MockLithionicsBleakClient,
        "_RESP",
        b"#,1,"
        + pack_id
        + b",0000,0000,4,30.0,31.0,329,337,333,0005,0102,330,331,332,333\r\n"
        + _PROTO_DEFS["fixed_stream"],
    )
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device(name="Li3-022724009"))

    assert await bms.update() == _RESULT_DEFS["fixed_stream"]
    assert "invalid pack ID" in caplog.text

    await bms.disconnect()


async def test_malformed_pack_not_persistent(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
) -> None:
    """Test that a malformed pack line is ignored and does not persist."""
    monkeypatch.setattr(
        MockLithionicsBleakClient,
        "_RESP",
        _PROTO_DEFS["fixed_stream"]
        + b"#,1,42,0000,0000,X,30.0,31.0,401,402,403,0015,0112,300,301,302,303\r\n",
    )
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device(name="Li3-022724009"))
    assert await bms.update() == _RESULT_DEFS["fixed_stream"]

    await bms.disconnect()


@pytest.mark.parametrize(
    "invalid_stream",
    [
        b"",
        b"\r\n",
        b"ERROR\r\n",
        b"1,2,3\r\n",
        b"&,\r\n",
        b"&,1,2\r\n",
        b"text\r\n",
    ],
    ids=[
        "empty",
        "blank_line",
        "error_only",
        "short_primary",
        "short_status",
        "status_only",
        "unknown_line",
    ],
)
async def test_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    invalid_stream: bytes,
) -> None:
    """Test data update with invalid stream data."""
    patch_bms_timeout("lithionics_bms")
    monkeypatch.setattr(MockLithionicsBleakClient, "_RESP", invalid_stream)
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


async def test_invalid_frame_length(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test handling of frames exceeding _BLE_MAX_ATTR_SIZE in notification handler."""
    patch_bms_timeout("lithionics_bms")
    monkeypatch.setattr(MockLithionicsBleakClient, "_RESP", b"A" * (BMS._BLE_MAX_ATTR_SIZE + 1))
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device())
    caplog.clear()
    result: BMSSample = {}

    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    assert len(bms._frame) == 0
    assert "invalid frame" in caplog.text

    await bms.disconnect()


def test_uuid_tx_not_implemented() -> None:
    """Test that TX UUID is intentionally not implemented for stream-only protocol."""
    with pytest.raises(NotImplementedError):
        BMS._uuid_tx()


@pytest.mark.parametrize("first_field", [b"1x", b"1" * 400], ids=["non_numeric", "too_long"])
async def test_non_numeric_field_raises_value_error(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    first_field: bytes,
) -> None:
    """Test that a non-numeric / overlong (but correctly shaped) primary field raises ValueError."""
    stream: bytes = (
        first_field
        + b",350,350,350,349,55,48,-3,99,000000\r\n&,1,319,006391,0136,2300,FF05,8700\r\n"
    )
    monkeypatch.setattr(MockLithionicsBleakClient, "_RESP", stream)
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device(name="Lithionics"))

    with pytest.raises(ValueError, match="BMS data incomplete"):
        await bms.update()

    await bms.disconnect()


@pytest.mark.parametrize(
    ("status_line", "expected"),
    [
        ("&,", {}),
        ("&,1,2", {"cycle_charge": 2.0}),
    ],
    ids=["status_min_fields", "status_remaining_ah_only"],
)
async def test_status_field_variants(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    status_line: str,
    expected: BMSSample,
) -> None:
    """Test status parsing variants with optional fields."""
    stream: bytes = b"1399,350,350,350,349,55,48,-3,99,000000\r\n" + status_line.encode() + b"\r\n"
    monkeypatch.setattr(MockLithionicsBleakClient, "_RESP", stream)
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device(name="Lithionics"))
    if expected:
        result: BMSSample = await bms.update()
    else:
        patch_bms_timeout("lithionics_bms")
        with pytest.raises(TimeoutError):
            await bms.update()
        await bms.disconnect()
        return

    for key, value in expected.items():
        assert result.get(key) == value

    await bms.disconnect()


async def test_fixed_length_status_code_masked(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
) -> None:
    """A real fault bit must surface, the benign idle value must not."""
    monkeypatch.setattr(
        MockLithionicsBleakClient,
        "_RESP",
        _PROTO_DEFS["fixed_stream"].replace(b",000100\r\n", b",000020\r\n"),
    )
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device(name="Li3-022724009"))
    result: BMSSample = await bms.update()

    assert result.get("problem_code") == 0x000020  # overcurrent
    assert result.get("problem") is True

    await bms.disconnect()


async def test_status_code_hex_letters(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
) -> None:
    """Test that a status code containing hex letters is decoded and masked."""
    monkeypatch.setattr(
        MockLithionicsBleakClient,
        "_RESP",
        _PROTO_DEFS["stream"].replace(b",000000\r\n", b",ABCDEF\r\n"),
    )
    patch_bleak_client(MockLithionicsBleakClient)

    bms = BMS(generate_ble_device(name="Lithionics"))
    result: BMSSample = await bms.update()

    assert result.get("problem_code") == 0x28CCED
    assert result.get("problem") is True

    await bms.disconnect()


def test_decode_data_skips_missing_message() -> None:
    """Test that data points of a message which was not received are skipped."""
    prim: bytes = b"1399,350,350,350,349,55,48,-3,99,000000"

    assert BMS._decode_data(BMS._FIELDS, {BMS._Msg.prim: prim}) == {
        "voltage": 13.99,
        "current": -3.0,
        "battery_level": 99,
    }


def test_decode_pack_skips_missing_fields() -> None:
    """Test that data points beyond the end of a pack line are skipped."""
    assert BMS._decode_pack(BMS._PFIELDS, b"#,1,1") == {}


def test_decode_temp_too_long() -> None:
    """Test that an overlong temperature field is rejected."""
    with pytest.raises(BMSDataError):
        BMS._decode_temp(b"x," + b"1" * 40, TempDp(start=1))
