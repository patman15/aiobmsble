"""Module to support CBT Power VB series BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
from string import hexdigits
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import BMSDp, BMSValue, CellDp, MatcherPattern, TempDp, lrc_modbus


class BMS(BaseBMS):
    """CBT Power VB series battery class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Creabest", "model": "VB series"}
    _HEAD: Final[bytes] = b"\x7e"
    _TAIL: Final[bytes] = b"\x0d"
    _CMD_VER: Final[int] = 0x11  # TX protocol version
    _RSP_VER: Final[bytes] = b"\x22"  # RX protocol version
    _LEN_POS: Final[int] = 9
    _MIN_LEN: Final[int] = _LEN_POS + 3 + len(_HEAD) + len(_TAIL) + 4
    _MAX_LEN: Final[int] = 255
    _MAX_DATA_LEN: Final[int] = 0xFFF
    _CELL_POS: Final[int] = 6

    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 2, 2, False, lambda x: x / 10),
        BMSDp("current", 0, 2, True, lambda x: x / 10),
        BMSDp("battery_level", 4, 2, False, lambda x: min(x, 100)),
        BMSDp("cycles", 7, 2, False),
        BMSDp("problem_code", 15, 6, False, lambda x: x & 0xFFF000FF000F),
    )
    _FIELDS_END: Final[int] = max(field.pos + field.size for field in _FIELDS)

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: bytes = b""
        self._exp_len: int = 0

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {  # Creabest
                "local_name": "VB?????????",
                "service_uuid": normalize_uuid_str("fff0"),
                "connectable": True,
            },
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("ffe0"), normalize_uuid_str("ffe5"))

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "ffe4"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "ffe9"

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""

        if len(data) > BMS._LEN_POS + 4 and data.startswith(BMS._HEAD):
            self._frame.clear()
            try:
                length: Final[int] = int(data[BMS._LEN_POS : BMS._LEN_POS + 4], 16)
                self._exp_len = length & BMS._MAX_DATA_LEN
                if BMS._lencs(length) != length >> 12:
                    self._exp_len = 0
                    self._log.debug("incorrect length checksum")
            except ValueError:
                self._exp_len = 0

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if len(self._frame) < min(self._exp_len + BMS._MIN_LEN, BMS._BLE_MAX_ATTR_SIZE):
            return

        if not self._frame.endswith(BMS._TAIL):
            self._log.debug("incorrect EOF")
            self._frame.clear()
            return

        if (len(self._frame) % 2) or not all(chr(c) in hexdigits for c in self._frame[1:-1]):
            self._log.debug("incorrect frame encoding")
            self._frame.clear()
            return

        if (ver := bytes.fromhex(self._frame[1:3].decode())) != BMS._RSP_VER:
            self._log.debug("unknown response frame version: 0x%X", int.from_bytes(ver))
            self._frame.clear()
            return

        if not self._check_integrity(
            self._frame, lrc_modbus, slice(1, -5), int(self._frame[-5:-1], 16), "little"
        ):
            self._frame.clear()
            return

        self._msg = bytes.fromhex(self._frame.strip(BMS._HEAD + BMS._TAIL).decode())
        self._msg_event.set()

    @staticmethod
    def _lencs(length: int) -> int:
        """Calculate the length checksum."""
        return (sum((length >> (i * 4)) & 0xF for i in range(3)) ^ 0xF) + 1 & 0xF

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: int, dev_id: int = 1, data: bytes = b"") -> bytes:
        """Assemble a Seplos VB series command."""
        raise_if(
            len(data) <= BMS._MAX_DATA_LEN,
            ValueError,
            f"data length must be <= {BMS._MAX_DATA_LEN}, got {len(data)}",
        )
        cdat: Final[bytes] = data + int.to_bytes(dev_id)
        frame = bytearray([BMS._CMD_VER, dev_id, 0x46, cmd])
        frame.extend(int.to_bytes(len(cdat) * 2 + (BMS._lencs(len(cdat) * 2) << 12), 2, "big"))
        frame.extend(cdat)
        frame.extend(int.to_bytes(lrc_modbus(frame.hex().upper().encode()), 2, "big"))
        return BMS._HEAD + frame.hex().upper().encode() + BMS._TAIL

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        await self._await_msg(BMS._cmd(0x42))
        result: BMSSample = {"cell_count": self._msg[BMS._CELL_POS]}
        temp_pos: Final[int] = BMS._CELL_POS + result.get("cell_count", 0) * 2 + 1
        temp_count: Final[int] = int.from_bytes(self._msg[temp_pos : temp_pos + 1])
        field_data_start: Final[int] = temp_pos + 2 * temp_count + 1
        if len(self._msg) < field_data_start + BMS._FIELDS_END:
            raise BMSDataError
        result["temp_count"] = temp_count
        result["cell_voltages"] = BMS._decode_cells(
            self._msg, CellDp(values=result.get("cell_count", 0), start=BMS._CELL_POS + 1)
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg,
            TempDp(
                start=temp_pos + 1,
                values=result.get("temp_count", 0),
                divider=10,
            ),
        )

        result |= BMS._decode_data(
            BMS._FIELDS,
            self._msg,
            start=field_data_start,
        )

        await self._await_msg(BMS._cmd(0x81, 1, b"\x01\x00"), max_size=20)
        result["design_capacity"] = (
            int.from_bytes(self._msg[6:8], byteorder="big", signed=False) // 10
        )

        return result
