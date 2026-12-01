"""Test the RoyPow BMS implementation."""

from asyncio import sleep
from collections.abc import Buffer
from typing import Final
from uuid import UUID

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str
import pytest

from aiobmsble import BMSConfig, BMSSample, TempSensor as TS
from aiobmsble.bms.roypow_bms import BMS
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import BMSBasicTests

BT_FRAME_SIZE = 20
BT_MODULE_MSG: Final[bytes] = b"AT+STAT\r\n"  # AT cmd from BLE module


_RESULT_DEFS: Final[BMSSample] = {
    "temp_count": 4,
    "voltage": 13.48,
    "current": 0.35,
    "battery_level": 96,
    "cycle_charge": 98.056,
    "cycles": 2,
    "cycle_energy": 1321.795,
    "power": 4.718,
    "battery_charging": True,
    "cell_count": 4,
    "cell_voltages": [3.375, 3.370, 3.369, 3.372],
    "temperature": [TS(19), TS(19), TS(19), TS(20)],
    "delta_cell_voltage": 0.006,
    "problem": False,
    "problem_code": 0,
    "chrg_mosfet": True,
    "dischrg_mosfet": True,
}


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


class MockRoyPowBleakClient(MockBleakClient):
    """Emulate a RoyPow BMS BleakClient."""

    CMDS: Final[dict[int, bytes]] = {
        0x02: b"\xea\xd1\x01\x04\xff\x02\xf9\xf5",
        0x03: b"\xea\xd1\x01\x04\xff\x03\xf8\xf5",
        0x04: b"\xea\xd1\x01\x04\xff\x04\xff\xf5",
    }
    RESP: Final[dict[int, bytes]] = {
        0x02: (  # cell info
            BT_MODULE_MSG  # add BT message in front
            + b"\xea\xd1\x01\x0f\xff\x02\x04\x04\x04\x0d\x2f\x0d\x2a\x0d\x29\x0d\x2c\xf6\xf5"
        ),
        0x03: (  # +0.35A
            b"\xea\xd1\x01\x1a\xff\x03\x32\x00\x23\x00\x00\x00\x00\x04\x3b\x3b\x3b\x3c\x00\x10"
            b"\x00\x00\x00\x0c\x07\x00\x00\x00\xef\xf5" + BT_MODULE_MSG  # BT message at the end
        ),
        0x04: (  # 13.5V, 96%, 98.2Ah/105.0Ah
            b"\xea\xd1\x01\x39\xff\x04\x01\x60\x02\x00\x02\x03\x00\x01\x04\x9a\x28\x05\x00\x01\x06"
            b"\x9e\x24\x07\x00\x01\x08\x7f\x7d\x09\xff\xff\x0a\x04\xd4\x0b\x00\x16\x4a\x70\x0c\x25"
            b"\x03\x17\x00\x51\x45\x05\x44\x0d\x2e\x0d\x29\x0d\x14\x4e\x00\x00\x00\x6f\xf5"
        ),
    }

    def _response(
        self, char_specifier: BleakGATTCharacteristic | int | str | UUID, data: Buffer
    ) -> bytes:

        if isinstance(char_specifier, str) and normalize_uuid_str(
            char_specifier
        ) == normalize_uuid_str("ffe1"):
            for k, v in self.CMDS.items():
                if bytes(data).startswith(v):
                    return self.RESP[k]

        return b""

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""

        assert self._notify_callback, "write to characteristics but notification not enabled"

        self._notify_callback("MockRoyPowBleakClient", bytearray(BT_MODULE_MSG))
        await sleep(0)

        resp: Final[bytes] = self._response(char_specifier, data)
        for notify_data in [
            resp[i : i + BT_FRAME_SIZE] for i in range(0, len(resp), BT_FRAME_SIZE)
        ]:
            self._notify_callback("MockRoyPowBleakClient", bytearray(notify_data))


async def test_update(patch_bleak_client, keep_alive_fixture: bool) -> None:
    """Test RoyPow BMS data update."""

    patch_bleak_client(MockRoyPowBleakClient)

    bms = BMS(generate_ble_device(), BMSConfig(keep_alive_fixture))

    assert await bms.update() == _RESULT_DEFS

    # query again to check already connected state
    await bms.update()
    assert bms.is_connected is keep_alive_fixture

    await bms.disconnect()


async def test_update_dischrg(monkeypatch: pytest.MonkeyPatch, patch_bleak_client) -> None:
    """Test RoyPow BMS data update."""

    patch_bleak_client(MockRoyPowBleakClient)

    neg_resp: dict[int, bytearray] = {
        k: bytearray(v) for k, v in MockRoyPowBleakClient.RESP.items()
    }

    neg_resp[0x3][6] |= 0x1  # make current negative
    neg_resp[0x3][28] ^= 0x1  # patch CRC
    neg_resp[0x4][30] = 0x0  # make runtime 255
    neg_resp[0x4][-2] ^= 0xFF  # patch CRC

    monkeypatch.setattr(MockRoyPowBleakClient, "RESP", neg_resp)

    bms = BMS(generate_ble_device(), BMSConfig(False))

    assert await bms.update() == _RESULT_DEFS | {
        "battery_charging": False,
        "current": -0.35,
        "power": -4.718,
        "runtime": 15300,
    }

    await bms.disconnect()


@pytest.fixture(
    name="wrong_response",
    params=[
        (
            b"\xee\xd1\x01\x0f\xff\x02\x04\x04\x04\x0d\x2f\x0d\x2a\x0d\x29\x0d\x2c\xf6\xf5",
            "wrong_SOF",
        ),
        (
            b"\xea\xd1\x01\x0f\xff\x02\x04\x04\x04\x0d\x2f\x0d\x2a\x0d\x29\x0d\x2c\xf6\xe5",
            "wrong_EOF",
        ),
        (
            b"\xea\xd1\x01\x0e\xff\x02\x04\x04\x04\x0d\x2f\x0d\x2a\x0d\x29\x0d\x2c\xf6\xf5",
            "wrong_length",
        ),
        (
            b"\xea\xd1\x01\x0f\xff\x02\x04\x04\x04\x0d\x2f\x0d\x2a\x0d\x29\x0d\x2c\x00\xf5",
            "wrong_CRC",
        ),
        (b"\x00\x00\x00\xf5", "critical_length"),
    ],
    ids=lambda param: param[1],
)
def fix_response(request: pytest.FixtureRequest) -> bytes:
    """Return faulty response frame."""
    assert isinstance(request.param[0], bytes)
    return request.param[0]


async def test_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    patch_bms_timeout,
    wrong_response: bytes,
) -> None:
    """Test data up date with BMS returning invalid data."""

    patch_bms_timeout()

    monkeypatch.setattr(
        MockRoyPowBleakClient,
        "RESP",
        MockRoyPowBleakClient.RESP | {0x2: wrong_response},
    )

    patch_bleak_client(MockRoyPowBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = {}
    with pytest.raises(TimeoutError):
        result = await bms.update()

    assert not result
    await bms.disconnect()


async def test_missing_message(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client, patch_bms_timeout
) -> None:
    """Test data up date with BMS returning no message type 4 but 8."""

    patch_bms_timeout()

    monkeypatch.setattr(
        MockRoyPowBleakClient,
        "RESP",
        MockRoyPowBleakClient.RESP
        | {0x4: b"\xea\xd1\x01\x0f\xff\x08\x04\x04\x04\x0d\x2f\x0d\x2a\x0d\x29\x0d\x2c\xfc\xf5"},
    )

    patch_bleak_client(MockRoyPowBleakClient)

    bms = BMS(generate_ble_device())

    with pytest.raises(ValueError, match="BMS data incomplete\\."):
        assert await bms.update() == {}
    await bms.disconnect()


@pytest.fixture(
    name="problem_response",
    params=[
        (
            (
                b"\xea\xd1\x01\x1a\xff\x03\x32\x00\x23\x00\x00\x01\x00\x04\x3b\x3b\x3b\x3c\x00\x10"
                b"\x00\x00\x00\x0c\x07\x00\x00\x00\xee\xf5"
            ),
            "first_bit",
        ),
        (
            (
                b"\xea\xd1\x01\x1a\xff\x03\x32\x00\x23\x80\x00\x00\x00\x04\x3b\x3b\x3b\x3c\x00\x10"
                b"\x00\x00\x00\x0c\x07\x00\x00\x00\x6f\xf5"
            ),
            "last_bit",
        ),
    ],
    ids=lambda param: param[1],
)
def prb_response(request: pytest.FixtureRequest) -> tuple[bytes, str]:
    """Return faulty response frame."""
    assert (
        isinstance(request.param, tuple)
        and isinstance(request.param[0], bytes)
        and isinstance(request.param[1], str)
    )
    return request.param


async def test_problem_response(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    problem_response: tuple[bytes, str],
) -> None:
    """Test data update with BMS returning error flags."""

    monkeypatch.setattr(
        MockRoyPowBleakClient,
        "RESP",
        MockRoyPowBleakClient.RESP | {0x3: problem_response[0]},
    )

    patch_bleak_client(MockRoyPowBleakClient)

    bms = BMS(generate_ble_device())

    result: BMSSample = await bms.update()
    assert result == _RESULT_DEFS | {
        "problem": True,
        "problem_code": 1 << (0 if problem_response[1] == "first_bit" else 23),
    }

    await bms.disconnect()
