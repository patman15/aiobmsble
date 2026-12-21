"""Module to support Genixgreen BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
from typing import ClassVar, Final, override

from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, TSKind
from aiobmsble._validation import raise_if
from aiobmsble.bms.cbtpwr_vb_bms import BMS as CBTPWR_BMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import BMSDp, BMSValue, CellDp, GattDef, MatcherPattern, TempDp, lrc_modbus


class BMS(CBTPWR_BMS):
    """Genixgreen BMS implementation (CBT Power VB frame family, protocol version 0xE1)."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Genixgreen", "model": "QDT30WD"}
    GATT: ClassVar[GattDef] = GattDef(
        services=(normalize_uuid_str("564b"),),
        rx="ffe4",
        tx="ffe9",
    )
    _CMD_VER = 0xE1  # TX protocol version
    _RSP_VER = b"\xe1"  # RX protocol version
    _CELL_POS = 7  # cell count position (device echoes the command byte)

    _FIELDS: tuple[BMSDp[BMSValue], ...] = (
        BMSDp("voltage", 2, 2, False, lambda x: x / 100),
        BMSDp("current", 0, 2, True, lambda x: x / 100),
        BMSDp("cycle_charge", 4, 2, False, lambda x: x / 100),
        BMSDp("cycles", 9, 2, False),
        BMSDp("battery_level", 11, 1, False),
        BMSDp("battery_health", 12, 1, False),
    )
    _FIELDS_END: int = max(field.pos + field.size for field in _FIELDS)
    _CAP_POS: Final[int] = 56  # design capacity position in the 0x47 reply
    _CAP_FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("design_capacity", _CAP_POS, 2, False, lambda x: x // 100),
    )

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "local_name": "QDT30WD*",
                "service_uuid": normalize_uuid_str("564b"),
                "connectable": True,
            },
        )

    @staticmethod
    @override
    @lru_cache(maxsize=32)
    def _cmd(cmd: int, dev_id: int = 0, data: bytes = b"") -> bytes:
        """Assemble a Genixgreen command frame."""
        raise_if(
            len(data) <= BMS._MAX_DATA_LEN,
            ValueError,
            f"data length must be <= {BMS._MAX_DATA_LEN}, got {len(data)}",
        )
        frame = bytearray([BMS._CMD_VER, dev_id, 0x46, cmd])
        frame.extend(int.to_bytes(len(data) * 2 + (BMS._lencs(len(data) * 2) << 12), 2, "big"))
        frame.extend(data)
        frame.extend(int.to_bytes(lrc_modbus(frame.hex().upper().encode()), 2, "big"))
        return BMS._HEAD + frame.hex().upper().encode() + BMS._TAIL

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        await self._await_msg(BMS._cmd(0x42))
        cells: Final[int] = self._msg[self._CELL_POS]
        result: BMSSample = {"cell_count": cells}
        temp_pos: Final[int] = self._CELL_POS + cells * 2 + 1
        temp_count: Final[int] = int.from_bytes(self._msg[temp_pos : temp_pos + 1])
        field_data_start: Final[int] = temp_pos + 2 * temp_count + 1
        if len(self._msg) < field_data_start + self._FIELDS_END:
            raise BMSDataError
        result["temp_count"] = temp_count
        result["cell_voltages"] = BMS._decode_cells(
            self._msg, CellDp(values=cells, start=self._CELL_POS + 1)
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg,
            TempDp(
                values=temp_count,
                start=temp_pos + 1,
                offset=40,
                types=(TSKind.CELL,) * (temp_count - 2) + (TSKind.AMBIENT, TSKind.PCB),
            ),
        )
        result |= BMS._decode_data(self._FIELDS, self._msg, start=field_data_start)

        await self._await_msg(BMS._cmd(0x47, 0, b"\x01"))
        if len(self._msg) < self._CAP_POS + 2:
            raise BMSDataError
        result |= BMS._decode_data(self._CAP_FIELDS, self._msg)

        return result
