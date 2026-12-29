"""Test the Renogy BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str
import pytest

from aiobmsble import (
    BMSConfig,
    BMSProblem,
    BMSSample,
    Limit,
    PrbType as PT,
    Severity as Sv,
    TempSensor as TS,
    Threshold,
)
from aiobmsble.bms.renogy_bms import BMS
from aiobmsble.plugin import crc_modbus
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_FRAME_SIZE = 512  # ATT max is 512 bytes


_RESULT_DEFS: Final[BMSSample] = {
    "battery_charging": False,
    "battery_level": 97.2,
    "cell_voltages": [3.5, 3.3, 3.3, 3.3],
    "cell_count": 4,
    "current": -0.86,
    "cycle_energy": 1321.92,
    "cycle_charge": 97.2,
    "cycles": 15,
    "delta_cell_voltage": 0.2,
    "design_capacity": 100,
    "power": -11.696,
    "problem": False,
    "problem_code": 0,
    "problems": [],
    "runtime": 406883,
    "temperatures": [TS(17.0)] * 2,
    "temp_count": 2,
    "voltage": 13.6,
    "charge_mosfet": False,
    "discharge_mosfet": False,
    "heater": False,
}


BASE_VALUE_CMD: Final[bytes] = b"\x30\x03\x13\xb2\x00\x07\xa4\x8a"

_LIMIT_CMD: Final[bytes] = b"\x30\x03\x14\x02\x00\x16\x64\x15"

# Synthetic limits block reply (registers 5200-5221); no recorded capture exists for this
# block, so the frame is constructed per the V1.7 protocol layout rather than captured:
# 5200 cell over voltage (3.5V), 5201 (3.6V), 5202 (3.3V), 5203 cell under voltage (3.2V),
# 5204 charge over temp (45.0degC), 5205 (50.0degC), 5206 (0.0degC), 5207 charge under temp
# (-10.0degC), 5208 charge over2 current (50.00A), 5209 charge over1 current (60.00A),
# 5210 (80.00A), 5211 module over voltage (14.6V), 5212 (15.0V), 5213 (12.8V),
# 5214 module under voltage (12.0V), 5215 discharge over temp (60.0degC), 5216 (65.0degC),
# 5217 (-10.0degC), 5218 discharge under temp (-20.0degC), 5219 discharge over2 current
# (100.00A), 5220 discharge over1 current (120.00A), 5221 (150.00A)
_LIMIT_RESP: Final[bytes] = (
    b"\x30\x03\x2c"
    b"\x00\x23\x00\x24\x00\x21\x00\x20"  # 5200-5203: cell voltage limits, 0.1V
    b"\x01\xc2\x01\xf4\x00\x00\xff\x9c"  # 5204-5207: charge temperature limits, 0.1degC
    b"\x13\x88\x17\x70\x1f\x40"  # 5208-5210: charge current limits, 0.01A
    b"\x00\x92\x00\x96\x00\x80\x00\x78"  # 5211-5214: module voltage limits, 0.1V
    b"\x02\x58\x02\x8a\xff\x9c\xff\x38"  # 5215-5218: discharge temperature limits, 0.1degC
    b"\x27\x10\x2e\xe0\x3a\x98"  # 5219-5221: discharge current limits, 0.01A
    b"\xe6\x84"  # CRC
)

_LIMIT_DEFS: Final[dict[Limit, Threshold]] = {
    Limit.CELL_OVP: Threshold(trip=3.5),
    Limit.CELL_UVP: Threshold(trip=3.2),
    Limit.CHARGE_OTP: Threshold(trip=45.0),
    Limit.CHARGE_UTP: Threshold(trip=-10.0),
    Limit.CHARGE_OCP: Threshold(trip=60.0),
    Limit.PACK_OVP: Threshold(trip=14.6),
    Limit.PACK_UVP: Threshold(trip=12.0),
    Limit.DISCHARGE_OTP: Threshold(trip=60.0),
    Limit.DISCHARGE_UTP: Threshold(trip=-20.0),
    Limit.DISCHARGE_OCP: Threshold(trip=120.0),
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockRenogyBleakClient(MockBleakClient):
    """Emulate a Renogy BMS BleakClient."""

    RESP: dict[bytes, bytes] = {
        b"\x30\x03\x13\x88\x00\x22\x45\x5c": (
            b"\x30\x03\x44\x00\x04\x00\x23\x00\x21\x00\x21\x00\x21\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xaa\x00"
            b"\xaa\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
            b"\x00\x00\x00\x00\x00\x00\x00\x00\x25\x74"
        ),  # cell count (4/16), cell [0.1] (3.5V, 3.3V*3), temp count (2/16), temp [0.1°C] (17,17)
        b"\x30\x03\x13\xf0\x00\x1c\x44\x95": (  # Serial, name, sw-version
            b"\x30\x03\x38\x00\x00\x00\x00\x00\x06\x00\x00\x00\x00\x00\xc8\x32\x30\x32\x31\x30\x35"
            b"\x32\x36\x00\x00\x00\x00\x00\x00\x00\x00\x20\x20\x20\x20\x20\x20\x20\x20\x52\x42\x54"
            b"\x31\x30\x30\x4c\x46\x50\x31\x32\x2d\x42\x54\x20\x20\x30\x31\x30\x30\x55\x2f"
        ),  # 08È20210526        RBT100LFP12-BT  0100
        BASE_VALUE_CMD: (
            b"\x30\x03\x0e\xff\xaa\x00\x88\x00\x01\x7b\xb0\x00\x01\x86\xa0\x00\x0f\xe0\x1e"
        ),  # -0.86A, 13.6V, 97.2Ah [mAh], 100Ah [mAh], (15 cycles (generated))
        b"\x30\x03\x13\xec\x00\x08\x85\x5c": (
            b"\x30\x03\x10\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x96\xa1"
        ),  # alarm flags
        b"\x30\x03\x14\x02\x00\x08\xe4\x1d": (
            b"\x30\x03\x10\x52\x42\x54\x31\x30\x30\x4c\x46\x50\x31\x32\x2d\x42\x54\x20\x20\x58\xbb"
        ),  # RBT100LFP12-BT
        _LIMIT_CMD: _LIMIT_RESP,
    }

    def _response(
        self, char_specifier: BleakGATTCharacteristic | int | str | UUID, cmd: bytes
    ) -> bytes:
        if isinstance(char_specifier, str) and normalize_uuid_str(
            char_specifier
        ) != normalize_uuid_str("ffd1"):
            return b""

        return self.RESP.get(cmd, b"")

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)

        assert self._notify_callback is not None

        resp: bytes = self._response(char_specifier, bytes(data))
        for notify_data in [
            resp[i : i + BT_FRAME_SIZE] for i in range(0, len(resp), BT_FRAME_SIZE)
        ]:
            self._notify_callback("MockRenogyBleakClient", bytearray(notify_data))


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test Renogy BMS data update."""

    patch_bleak_client(MockRenogyBleakClient)

    bms = BMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_limits(patch_bleak_client) -> None:
    """Test that the BMS reports protection thresholds from the limits block."""

    patch_bleak_client(MockRenogyBleakClient)

    bms = BMS(generate_ble_device())

    assert await bms.limits() == _LIMIT_DEFS

    await bms.disconnect()


async def test_device_info(patch_bleak_client) -> None:
    """Test that the BMS returns initialized dynamic device information."""
    patch_bleak_client(MockRenogyBleakClient)
    bms = BMS(generate_ble_device())
    assert await bms.device_info() == MockBleakClient.default_info | {
        "serial_number": "20210526",
        "name": "RBT100LFP12-BT",
        "sw_version": "0100",
    }


@pytest.mark.parametrize(
    "wrong_response",
    [
        b"\x30\x03\x0c\x00\x00\x00\x88\x00\x01\x7b\xb0\x00\x01\x86\xa0\x0d\xeb",
        b"\x31\x03\x0c\x00\x00\x00\x88\x00\x01\x7b\xb0\x00\x01\x86\xa0\x0c\xeb",
        b"\x30\x03\x0d\x00\x00\x00\x88\x00\x01\x7b\xb0\x00\x01\x86\xa0\x0c\xeb",
        bytes(2),
    ],
    ids=[
        "wrong_CRC",
        "wrong_SOF",
        "wrong_length",
        "critical_length",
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
        MockRenogyBleakClient,
        "RESP",
        MockRenogyBleakClient.RESP | {BASE_VALUE_CMD: wrong_response},
    )

    patch_bleak_client(MockRenogyBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


async def test_short_alarm_response(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test that a valid but too short alarm flag response is rejected."""

    frame: Final[bytes] = b"\x30\x03\x00"  # no data bytes
    monkeypatch.setattr(
        MockRenogyBleakClient,
        "RESP",
        MockRenogyBleakClient.RESP
        | {
            b"\x30\x03\x13\xec\x00\x08\x85\x5c": bytes(
                frame + crc_modbus(frame).to_bytes(2, "little")
            )
        },
    )
    patch_bleak_client(MockRenogyBleakClient)

    bms = BMS(generate_ble_device())

    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        await bms.update()

    await bms.disconnect()


async def test_problem_response(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test data update with BMS returning error flags."""

    monkeypatch.setattr(
        MockRenogyBleakClient,
        "RESP",
        MockRenogyBleakClient.RESP
        | {
            b"\x30\x03\x13\xec\x00\x08\x85\x5c": (
                b"\x30\x03\x10\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xd6"
                b"\xd1"
            )
        },
    )

    patch_bleak_client(MockRenogyBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = await bms.update()
    assert result == _RESULT_DEFS | {
        "problem": True,
        "problem_code": 0xFFFFFFFFFFFFFFFFFFFFFFFFFFF100FF,
        "problems": [
            BMSProblem(PT.SHORT_CIRCUIT, Sv.PROTECT, "Short circuit"),
            BMSProblem(PT.CHARGE_OC, Sv.PROTECT, "Charge overcurrent 2"),
            BMSProblem(PT.DISCHARGE_OC, Sv.PROTECT, "Discharge overcurrent 2"),
            BMSProblem(PT.PACK_OV, Sv.PROTECT, "Pack overvoltage"),
            BMSProblem(PT.CELL_UV, Sv.PROTECT, "Cell undervoltage"),
            BMSProblem(PT.CELL_OV, Sv.PROTECT, "Cell overvoltage"),
            BMSProblem(PT.CHARGE_OC, Sv.PROTECT, "Charge overcurrent 1"),
            BMSProblem(PT.DISCHARGE_OC, Sv.PROTECT, "Discharge overcurrent 1"),
            BMSProblem(PT.DISCHARGE_UT, Sv.PROTECT, "Discharge undertemperature"),
            BMSProblem(PT.DISCHARGE_OT, Sv.PROTECT, "Discharge overtemperature"),
            BMSProblem(PT.CHARGE_UT, Sv.PROTECT, "Charge undertemperature"),
            BMSProblem(PT.CHARGE_OT, Sv.PROTECT, "Charge overtemperature"),
            BMSProblem(PT.PACK_UV, Sv.PROTECT, "Pack undervoltage"),
            *[
                BMSProblem(PT.UNKNOWN, Sv.WARN, f"Unknown problem bit {bit}")
                for bit in range(32, 128)
            ],
        ],
        "charge_mosfet": True,
        "discharge_mosfet": True,
        "heater": True,
    }

    await bms.disconnect()
