"""Test the Saftkiste BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from datetime import UTC, datetime
from typing import Final
from uuid import UUID
from zlib import crc32

from bleak.backends.characteristic import BleakGATTCharacteristic
import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS, TSKind
from aiobmsble.bms.saftkiste_bms import BMS
from aiobmsble.exceptions import BMSAuthError
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

_PROTO_DEFS: Final[dict[bytes, bytes]] = {
    b"\xf0\xff\x02": (
        b"\xf0\xff\x02\xe0\x93\x04\x00\xa7\x8a\x04\x00\x2c\x01\x0c\x36\xf5\xff\x84\x0d\x7f\x0d\x85"
        b"\x0d\x84\x0d\x21\x00\xb1\x02\xfe\x02\x00\x01\x00\x00\x00\x04\x0e\x00\x00\x00\x03\x00\x03"
        b"\x01\x00\x12"
    ),
    b"\xf0\xff\x03": (
        b"\xf0\xff\x03\x00\x00\x44\x74\x96\x77\x4a\x69\x00\x00\x00\x01\x03\x1e\x42\x47\x01\x00\xc1"
        b"\x26\xe0\x93\x04\x00\x00\x03\x03\x2c\xc5\x02\x00\x06\x00\x00\x00\x00\x00\x00\xff\xee"
    ),
    b"\xf0\xff\x04": (
        b"\xf0\xff\x04\x00\x48\xe7\x29\x0a\x63\x38\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
        b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\xb8"
    ),
    b"\xf0\xff\x05": (b"\xf0\xff\x04\x00\x00\x00\x00\x00\x00\x00\x00\x10\x00\x00\x00\x2d"),
    b"\xf0\xff\x10": (  # correct password response
        b"\xf0\xff\x00\xe0\x93\x04\x00\x97\x8d\x04\x00\x2c\x01\xa8\x34\xb8\xff\x2f\x0d\x24\x0d\x2d"
        b"\x0d\x28\x0d\x21\x00\x47\x05\xc2\x05\x00\x01\x00\x00\x00\x04\x0e\x6a"
    ),
    b"\xf0\xff\x43": (  # ... \x01\x01\xe7\x80\x69\x96
        b"\xf0\xff\x43\x01\x01\xe7\x80\x69\x6f\x23\x27\x23\xe1\x22\x9a\x22\x53\x22\x0d\x22\xc6\x21"
        b"\x7f\x21\x37\x21\xef\x20\xa6\x20\x5d\x20\x14\x20\xcb\x1f\x84\x1f\x46\x1f\x0d\x1f\xf1\x1e"
        b"\xc6\x1e\xa3\x1e\x70\x1e\x2e\x1e\xe7\x1d\x9f\x1d\x57\x1d\x0f\x1d\xc7\x1c\x7f\x1c\x37\x1c"
        b"\xef\x1b\xa6\x1b\x5f\x1b\x17\x1b\xcf\x1a\x87\x1a\x3f\x1a\xf7\x19\xaf\x19\x6e\x19\x3b\x19"
        b"\x12\x19\xf5\x18\xdd\x18\xc3\x18\x95\x18\x57\x18\x11\x18\xc9\x17\xe9\x26\x44"
    ),
}

_RESULT_DEFS: Final[BMSSample] = {
    "battery_charging": False,
    "battery_health": 100.0,
    "cell_count": 4,
    "cell_voltages": [
        3.46,
        3.455,
        3.461,
        3.46,
    ],
    "current": -0.11,
    "cycles": 33,
    "delta_cell_voltage": 0.006,
    "design_capacity": 300,
    "full_charge": 300.0,
    "power": -1.522,
    "problem": False,
    "voltage": 13.836,
    "battery_level": 99.2,
    "cycle_charge": 297.639,
    "cycle_energy": 4118.133,
    "runtime": 9740912,
    "balancer": False,
    "heater": False,
    "problem_code": 0,
    "temperatures": [TS(6.89, TSKind.CELL), TS(7.66, TSKind.PCB)],
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockSaftkisteBleakClient(MockBleakClient):
    """Emulate a Saftkiste BMS BleakClient."""

    _RESP: Final[dict[bytes, bytes]] = _PROTO_DEFS
    _AUTH_PREFIX: Final[bytes] = b"\xf0\xff\x10"
    _AUTH_SECRET: Final[bytes] = b"123456"
    _AUTH_FAIL_MSG: Final[bytearray] = bytearray(_AUTH_PREFIX + b"\x00\x07")

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)
        assert self._notify_callback is not None

        data_b = bytes(data)
        if data_b.startswith(self._AUTH_PREFIX) and (
            data_b[3:9] != self._AUTH_SECRET
            or crc32(data_b[:-1]) & 0xFF != data_b[-1]
            or not (0 < datetime.now(UTC).timestamp() - int.from_bytes(data_b[-5:-1], "little") < 1)
        ):
            self._notify_callback("MockSaftkisteBleakClient", self._AUTH_FAIL_MSG)
            return
        self._notify_callback(
            "MockSaftkisteBleakClient", bytearray(self._RESP.get(data_b[:3], b""))
        )


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Saftkiste BMS data update."""

    patch_bleak_client(MockSaftkisteBleakClient)

    bms = BMS(
        generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture, secret="123456")
    )

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


@pytest.mark.parametrize(
    ("wrong_response"),
    [
        b"",
        b"\xf0\xff",
        b"\x00\xff\x03",
        _PROTO_DEFS[b"\xf0\xff\x02"],
        b"\xf0\xff\x43\x01\x01\xe7\x80\x69\xff",
        b"\xf0\xff\x11",
    ],
    ids=["empty", "no_type", "wrong_SOF", "wrong_response", "wrong_CRC", "wrong_type"],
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
        MockSaftkisteBleakClient,
        "_RESP",
        _PROTO_DEFS | {b"\xf0\xff\x03": bytearray(wrong_response)},
    )
    patch_bleak_client(MockSaftkisteBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(secret="123456"))

    result: BMSSample = {}
    with pytest.raises((TimeoutError, ValueError)):
        result = await bms.update()

    assert not result
    await bms.disconnect()


@pytest.mark.parametrize(
    ("secret", "exception"),
    [
        ("no_number", ValueError),
        ("012345", BMSAuthError),
    ],
    ids=["invalid_secret", "wrong_password"],
)
async def test_invalid_secret(
    patch_bleak_client,
    secret: str,
    exception: type[Exception],
) -> None:
    """Test that an invalid or wrong secret is handled correctly."""

    patch_bleak_client(MockSaftkisteBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(secret=secret))

    result: BMSSample = {}
    with pytest.raises(exception):
        result = await bms.update()

    assert not result
    await bms.disconnect()


async def test_device_info(patch_bleak_client) -> None:
    """Test that the hardware/software version is reported."""

    patch_bleak_client(MockSaftkisteBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(secret="123456"))

    assert await bms.device_info() == MockBleakClient.default_info | {
        "hw_version": "0.4",
        "sw_version": "1.4",
    }
    await bms.disconnect()


async def test_missing_secret(patch_bleak_client, caplog: pytest.LogCaptureFixture) -> None:
    """Test that a missing secret only logs a warning but continues."""

    patch_bleak_client(MockSaftkisteBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.update() == _RESULT_DEFS
    assert "no password provided" in caplog.text

    await bms.disconnect()
