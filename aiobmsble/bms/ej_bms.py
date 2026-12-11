"""Module to support E&J Technology BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from enum import IntEnum
import logging
from string import hexdigits
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice

from aiobmsble import BMSConfig, BMSInfo, BMSSample, PrbType as PT, TempSensor
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSPrbDef, BMSValue, MatcherPattern, crc_sum


class BMS(BaseBMS):
    """E&J Technology BMS implementation.

    - Standard E&J (two-command protocol: RT + CAP)
    - Metrisun / Chins (single-frame protocol, 140 bytes)
    """

    class Cmd(IntEnum):
        """BMS operation codes."""

        RT = 0x2
        CAP = 0x10

    INFO: ClassVar[BMSInfo] = {"manufacturer": "E&J Technology", "model": "smart BMS"}
    _BT_MODULE_MSG: Final[bytes] = b"\x41\x54\x0d\x0a"  # BLE module message
    _IGNORE_CRC: Final[str] = "libattU"
    _HEAD: Final[bytes] = b"\x3a"
    _TAIL: Final[bytes] = b"\x7e"
    _CELL_POS: Final[int] = 12
    _MAX_CELLS: Final[int] = 16
    _PRB_MASK: Final[int] = 0x0FFC
    _FIELDS: tuple[BMSDp[BMSValue], ...] = (
        BMSDp("current", 44, 4, False, lambda x: ((x >> 16) - (x & 0xFFFF)) / 100, Cmd.RT),
        BMSDp("battery_level", 61, 1, False, idx=Cmd.RT),
        BMSDp("cycle_charge", 7, 2, False, lambda x: x / 10, Cmd.CAP),
        BMSDp(
            "temperature", 48, 1, False, lambda x: [TempSensor(x - 40)], Cmd.RT
        ),  # only 1st sensor relevant
        BMSDp("cycles", 57, 2, False, idx=Cmd.RT),
        BMSDp("problem_code", 52, 2, False, lambda x: x & BMS._PRB_MASK, Cmd.RT),
        BMSDp("dischrg_mosfet", 52, 1, False, lambda x: bool(x & 0x10), Cmd.RT),
        BMSDp("chrg_mosfet", 52, 1, False, lambda x: bool(x & 0x20), Cmd.RT),
        BMSDp("balancer", 55, 2, False, int, idx=Cmd.RT),
        BMSDp("heater", 54, 1, False, bool, Cmd.RT),
        BMSDp("design_capacity", 66, 2, False, lambda x: x // 10, Cmd.RT),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (  # bits 0, 1, 12-15 are masked by _PRB_MASK
        BMSPrbDef(1 << 2, PT.PACK_OV),
        BMSPrbDef(1 << 3, PT.PACK_UV),
        BMSPrbDef(1 << 4, PT.CHARGE_OC),
        BMSPrbDef(1 << 5, PT.SHORT_CIRCUIT),
        BMSPrbDef(1 << 6, PT.DISCHARGE_OC, text="Discharge overcurrent 1"),
        BMSPrbDef(1 << 7, PT.DISCHARGE_OC, text="Discharge overcurrent 2"),
        BMSPrbDef(1 << 8, PT.CHARGE_OT),
        BMSPrbDef(1 << 9, PT.CHARGE_UT),
        BMSPrbDef(1 << 10, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 11, PT.DISCHARGE_UT),
    )

    @override
    def __init__(
        self,
        ble_device: BLEDevice,
        config: BMSConfig | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize private BMS members."""
        super().__init__(ble_device, config, logger)
        self._msg: bytes = b""

    @staticmethod
    @override
    def matcher_dict_list() -> list[MatcherPattern]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            [  # Lithtech Energy (2x), Volthium
                MatcherPattern(local_name=pattern, connectable=True)
                for pattern in ("L-12V???AH-*", "LT-12V-*", "V-12V???Ah-*")
            ]
            + [  # Fliteboard, Electronix battery
                {
                    "local_name": "libatt*",
                    "manufacturer_id": 21320,
                    "connectable": True,
                },
                {"local_name": "SV12V*", "manufacturer_id": 33384, "connectable": True},
            ]
            + [  # LiTime
                MatcherPattern(  # LiTime based on serial #
                    local_name="LT-12???BG-A0[0-6]*",
                    manufacturer_id=m_id,
                    connectable=True,
                )
                for m_id in (33384, 22618)
            ]
            + [  # LiTime based on serial #
                {
                    "local_name": "LT-24???B-A00[0-2]*",
                    "manufacturer_id": 22618,
                    "connectable": True,
                }
            ]
            + [  # Chins/MOBILEKTRO Battery "G-{voltage}V{capacity}Ah-{serial}"
                MatcherPattern(local_name="G-[0-5][2-8]V[0-9]*A[Hh]-[0-9]*", connectable=True),
            ]
        )

    @staticmethod
    @override
    def uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return ("6e400001-b5a3-f393-e0a9-e50e24dcca9e",)

    @staticmethod
    @override
    def uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "6e400003-b5a3-f393-e0a9-e50e24dcca9e"

    @staticmethod
    @override
    def uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "6e400002-b5a3-f393-e0a9-e50e24dcca9e"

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
            if len(self._frame) > 10 and all(chr(c) in hexdigits for c in self._frame[7:11])
            else BMS._MAX_MSG_LEN
        )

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
            self._log.debug(
                "incorrect frame length %i != %i",
                len(self._frame),
                exp_frame_len,
            )
            self._frame.clear()
            return

        if not self.name.startswith(BMS._IGNORE_CRC) and not self._check_integrity(
            self._frame,
            lambda x: crc_sum(x) ^ 0xFF,
            slice(1, -3),
            int(self._frame[-3:-1], 16),
        ):
            self._frame.clear()
            return

        self._log.debug(
            "address: 0x%X, command 0x%X, version: 0x%X, length: 0x%X",
            int(self._frame[1:3], 16),
            int(self._frame[3:5], 16) & 0x7F,
            int(self._frame[5:7], 16),
            len(self._frame),
        )
        self._msg = bytes.fromhex(self._frame[1:-1].decode())
        self._msg_event.set()

    async def _query_bms(self) -> dict[int, bytes]:
        """Return query result for RT (and optionally CAP) data."""
        raw_data: dict[int, bytes] = {}
        for cmd in (b":000250000E03~", b":001031000E05~"):
            await self._await_msg(cmd)
            rsp: int = self._msg[1] & 0x7F
            raw_data[rsp] = self._msg
            if rsp == BMS.Cmd.RT and len(self._msg) == 0x45:
                # handle single-frame variants (metrisun, Chins)
                self._log.debug("single frame protocol detected")
                raw_data[BMS.Cmd.CAP] = bytes(7) + self._msg[62:]
                break
        return raw_data

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        raw_data: Final[dict[int, bytes]] = await self._query_bms()

        if raw_data.keys() != set(BMS.Cmd) or not all(raw_data.values()):
            return {}

        result: BMSSample = self._decode_data(BMS._FIELDS, raw_data) | BMSSample(
            cell_voltages=BMS._decode_cells(
                raw_data[BMS.Cmd.RT], cells=BMS._MAX_CELLS, start=BMS._CELL_POS
            )
        )

        return result
