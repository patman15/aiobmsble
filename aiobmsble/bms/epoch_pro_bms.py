"""Module to support Epoch Pro BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, PackSample, TempSensor as TS
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import (
    UINT16_MAX,
    BMSDp,
    BMSPackValue,
    BMSValue,
    CellDp,
    MatcherPattern,
    TempDp,
    crc_modbus,
)


class BMS(BaseBMS):
    """Epoch Pro BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Epoch", "model": "Pro"}
    _HEAD: Final[bytes] = b"\xfa"
    _PROT: Final[bytes] = b"\xf3"
    _CMD: Final[bytes] = b"\x16"
    _CELLNUM_POS: Final[int] = 55  # number of cells in pack
    _CELL_POS: Final[int] = 77  # position of first cell voltage in pack
    _TEMPNUM_POS: Final[int] = 56  # number of temperature sensors in pack
    _TEMP_POS: Final[int] = 109  # position of first temperature sensor in pack
    _HEAD_LEN: Final[int] = 5
    _MIN_LEN: Final[int] = 7  # HEAD, CMD, VER, DEV, LEN, CRC (2 bytes)
    _SYS_KEY: Final[int] = 0x016E  # device 1, length 0x6E
    _PACK_LEN: Final[int] = 0xA4
    _MAX_PACKS: Final[int] = 0x10

    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("battery_level", 8, 2, False),
        BMSDp("battery_health", 10, 2, False),
        BMSDp("voltage", 14, 2, False, lambda x: x / 100),
        BMSDp("current", 16, 2, True),
        BMSDp("temperatures", 18, 2, True, lambda x: [TS(x / 10)]),
        BMSDp("pack_count", 42, 2, False),
        BMSDp("design_capacity", 108, 2, False),
        # problem_code at offset 100 (8 bytes) is not verified
    )

    _PFIELDS: Final[tuple[BMSDp[BMSPackValue], ...]] = (
        BMSDp("cycles", 16, 2, False, lambda x: x),
        BMSDp("voltage", 46, 2, False, lambda x: x / 100),
        BMSDp("current", 48, 2, True, lambda x: x / 100),
        BMSDp("battery_level", 66, 2, False, lambda x: x / 10),
        BMSDp("battery_health", 68, 2, False),
    )

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._exp_len: int = 0
        self._msg: dict[int, bytes] = {}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "service_uuid": BMS._uuid_services()[0],
                "service_data_uuid": normalize_uuid_str("3333"),
                "connectable": True,
            },
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("ffe0"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "ffe4"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "ffe1"

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""

        if len(data) >= BMS._MIN_LEN and data.startswith(BMS._HEAD + BMS._PROT + BMS._CMD):
            self._frame.clear()
            self._exp_len = data[4] + BMS._MIN_LEN

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if not self._exp_len or len(self._frame) < self._exp_len:
            if not self._exp_len:
                self._frame.clear()
            return

        if len(self._frame) != self._exp_len:
            self._log.debug(
                "wrong data length (%i!=%s): %s",
                len(self._frame),
                self._exp_len,
                self._frame,
            )

        frame: Final[bytes] = bytes(self._frame[: self._exp_len])
        self._frame.clear()
        self._exp_len = 0

        if not self._check_integrity(frame, crc_modbus, slice(None, -2), slice(-2, None), "little"):
            return

        self._msg[frame[3] << 8 | frame[4]] = frame
        self._msg_event.set()

    @staticmethod
    def _cmd(device: int, start: int, count: int) -> bytes:
        """Assemble a Seplos BMS command."""
        raise_if(start >= 0, ValueError, f"start must be >= 0, got {start}")
        raise_if(count > 0, ValueError, f"count must be positive, got {count}")
        raise_if(
            start + count <= UINT16_MAX, ValueError, f"end must be <= 65535, got {start + count}"
        )
        frame: bytearray = (
            bytearray(BMS._HEAD + BMS._PROT + BMS._CMD)
            + int.to_bytes(start, 2, byteorder="big")
            + int.to_bytes(device, 1)
            + int.to_bytes(count, 2, byteorder="big")
        )
        frame += int.to_bytes(crc_modbus(frame), 2, byteorder="little")
        return bytes(frame)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        self._msg.clear()
        await self._await_msg(BMS._cmd(1, 0x7654, 0x37))
        if BMS._SYS_KEY not in self._msg:
            raise BMSDataError

        result: BMSSample = BMS._decode_data(
            BMS._FIELDS, self._msg[BMS._SYS_KEY], start=BMS._HEAD_LEN
        )

        for pack in range(1, 1 + min(result.get("pack_count", 0), BMS._MAX_PACKS)):
            await self._await_msg(BMS._cmd(pack, 0x75F8, 0x52))
            if (pack_key := pack << 8 | BMS._PACK_LEN) not in self._msg:
                raise BMSDataError
            pack_response: bytes = self._msg[pack_key]

            pack_sample: PackSample = BMS._decode_pack(
                BMS._PFIELDS, pack_response, start=BMS._HEAD_LEN
            )
            pack_sample["cell_voltages"] = BMS._decode_cells(
                pack_response, CellDp(values=pack_response[BMS._CELLNUM_POS], start=BMS._CELL_POS)
            )
            pack_sample["temperatures"] = BMS._decode_temp(  # 4x cell temperature + 4 reserved
                pack_response,
                TempDp(start=BMS._TEMP_POS, values=pack_response[BMS._TEMPNUM_POS]),
            )
            result.setdefault("packs", []).append(pack_sample)

        return result
