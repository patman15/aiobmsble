"""Module to support PowerBoozt Batteries.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from string import hexdigits
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, PrbType as PT
from aiobmsble.bms.ej_bms import BMS as EJBMS
from aiobmsble.plugin import BMSDp, BMSPrbDef, BMSValue, CellDp, MatcherPattern, TempDp, crc_sum


class BMS(EJBMS):
    """PowerBoozt battery implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Powerboozt", "model": "battery"}
    _FIELDS: tuple[BMSDp[BMSValue], ...] = (
        BMSDp("battery_charging", 45, 1, False, lambda x: bool(x & 0x1)),
        BMSDp("battery_level", 69, 1, False),
        BMSDp("current", 54, 4, True, lambda x: (x & 0x7FFFFFFF) * (-1 if (x >> 31) else 1) / 1000),
        BMSDp("cycles", 67, 2, False),
        BMSDp("design_capacity", 70, 4, False, lambda x: x // 1000),
        BMSDp("voltage", 62, 2, False, lambda x: x / 1000),
        BMSDp("problem_code", 44, 2, False, lambda x: x & BMS._PRB_MASK),
        BMSDp("heater", 104, 4, False, bool),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(1 << 4, PT.CHARGE_OC),
        BMSPrbDef(1 << 5, PT.SHORT_CIRCUIT),
        BMSPrbDef(1 << 6, PT.DISCHARGE_OC),
        BMSPrbDef(1 << 7, PT.DISCHARGE_OC),
        BMSPrbDef(1 << 2, PT.CELL_OV),
        BMSPrbDef(1 << 8, PT.CHARGE_OT),
        BMSPrbDef(1 << 9, PT.CHARGE_UT),
        BMSPrbDef(1 << 3, PT.CELL_UV),
        BMSPrbDef(1 << 10, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 11, PT.DISCHARGE_UT),
    )

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "local_name": "BT-Battery*",
                "manufacturer_id": 32516,
                "service_uuid": BMS._uuid_services()[0],
                "connectable": True,
            },
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("fff0"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "fff1"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "fff2"

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""

        if data.startswith(BMS._BT_MODULE_MSG):
            self._log.debug("filtering AT cmd")
            if not (data := data.removeprefix(BMS._BT_MODULE_MSG)):
                return

        if data.startswith(BMS._HEAD):  # check for beginning of frame
            self._frame.clear()

        self._frame.extend(data)

        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        exp_frame_len: Final[int] = (
            min(int(self._frame[7:11], 16), BMS._MAX_MSG_LEN)
            if len(self._frame) > BMS._HEX_LEN_END
            and all(chr(c) in hexdigits for c in self._frame[7:11])
            else BMS._MAX_MSG_LEN
        )
        self._frame = self._frame.replace(b"\x00", b"")

        if len(self._frame) < exp_frame_len:
            return

        if not self._frame.endswith(BMS._TAIL):
            self._log.debug("incorrect EOF")
            self._frame.clear()
            return

        if (len(self._frame) % 2) or not all(chr(c) in hexdigits for c in self._frame[1:-1]):
            self._log.debug("incorrect frame encoding")
            self._frame.clear()
            return

        if len(self._frame) != exp_frame_len:
            self._log.debug("incorrect frame length %i != %i", len(self._frame), exp_frame_len)
            self._frame.clear()
            return

        self._log.debug(
            "address: 0x%X, command 0x%X, version: 0x%X, length: 0x%X",
            int(self._frame[1:3], 16),
            int(self._frame[3:5], 16) & 0x7F,
            int(self._frame[5:7], 16),
            len(self._frame),
        )

        msg: Final[bytes] = bytes.fromhex(self._frame[1:-1].decode())

        if not self._check_integrity(msg, lambda x: crc_sum(x) ^ 0xFF, slice(1, -1), msg[-1]):
            self._frame.clear()
            return

        self._msg = msg
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        # query real-time information and capacity
        await self._await_msg(b":015150000EFE~")

        return self._decode_data(BMS._FIELDS, self._msg) | {
            "cell_voltages": BMS._decode_cells(
                self._msg, CellDp(values=BMS._MAX_CELLS, start=BMS._CELL_POS)
            ),
            "temperatures": BMS._decode_temp(
                self._msg, TempDp(start=48, values=4, size=1, signed=False, offset=40)
            ),
        }
