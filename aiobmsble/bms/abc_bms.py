"""Module to support ABC BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import contextlib
from functools import lru_cache
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, PrbType as PT, Severity as Sv
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import (
    UINT8_MAX,
    BMSDp,
    BMSPrbDef,
    BMSValue,
    CellDp,
    MatcherPattern,
    TempDp,
    b2str,
    crc8,
)


class BMS(BaseBMS):
    """ABC BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Chunguang Song", "model": "ABC-BMS"}
    _HEAD_CMD: Final[int] = 0xEE
    _HEAD_RESP: Final[bytes] = b"\xcc"
    _INFO_LEN: Final[int] = 0x14
    _MAX_CELL: Final[int] = 32
    _CELL_MSG_TYPE: Final[int] = 0xF4
    _EXP_REPLY: Final[dict[int, set[int]]] = {  # wait for these replies
        0xC0: {0xF1},
        0xC1: {0xF0, 0xF2},
        0xC2: {0xF0, 0xF3, _CELL_MSG_TYPE},  # 4 cells per F4 message
        0xC3: {0xF5, 0xF6, 0xF7, 0xF8, 0xFA},
        0xC4: {0xF9},
    }
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("temp_count", 4, 1, False, idx=0xF2),
        BMSDp("voltage", 2, 3, False, lambda x: x / 1000, 0xF0),
        BMSDp("current", 5, 3, True, lambda x: x / 1000, 0xF0),
        BMSDp("design_capacity", 8, 3, False, lambda x: x // 1000, 0xF0),
        BMSDp("battery_level", 16, 1, False, idx=0xF0),
        BMSDp("cycle_charge", 11, 3, False, lambda x: x / 1000, 0xF0),
        BMSDp("cycles", 14, 2, False, idx=0xF0),
        BMSDp(  # only first bit per byte is used
            "problem_code",
            2,
            16,
            False,
            lambda x: sum(((x >> (i * 8)) & 1) << i for i in range(16)),
            0xF9,
        ),
        BMSDp("charge_mosfet", 2, 1, False, bool, 0xF2),
        BMSDp("discharge_mosfet", 3, 1, False, bool, 0xF2),
        BMSDp("heater", 8, 1, False, bool, 0xF3),
        BMSDp("balancing_cells", 10, 1, False, idx=0xF3),
    )
    _RESPS: Final[set[int]] = {field.idx for field in _FIELDS} | {_CELL_MSG_TYPE}  # cell voltages
    # problem_code bit i = status flag i (0xF9 byte 2 + i)
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(1 << 0, PT.CELL_OV),  # COV
        BMSPrbDef(1 << 1, PT.OTHER, Sv.INFO, text="Fully charged"),  # FC
        BMSPrbDef(1 << 2, PT.OTHER, text="SOC overcharge"),  # SOCC
        BMSPrbDef(1 << 3, PT.CHARGE_OT),  # OTC
        BMSPrbDef(1 << 4, PT.CHARGE_UT),  # UTC
        BMSPrbDef(1 << 5, PT.FET_OT),  # BOTC
        BMSPrbDef(1 << 6, PT.CELL_UV),  # CUV
        BMSPrbDef(1 << 7, PT.OTHER, Sv.INFO, text="Fully discharged"),  # FD
        BMSPrbDef(1 << 8, PT.LOW_SOC),  # SOCD
        BMSPrbDef(1 << 9, PT.DISCHARGE_OT),  # OTD
        BMSPrbDef(1 << 10, PT.DISCHARGE_UT),  # UTD
        BMSPrbDef(1 << 11, PT.FET_OT),  # BOTD
        BMSPrbDef(1 << 12, PT.SHORT_CIRCUIT, text="Discharge short circuit"),  # SCD
        BMSPrbDef(1 << 13, PT.DISCHARGE_OC),  # OCD
        BMSPrbDef(1 << 14, PT.PACK_UV),  # UVP
        BMSPrbDef(1 << 15, PT.PACK_OV),  # OVP
    )

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: dict[int, bytes] = {}
        self._exp_reply: set[int] = set()

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            MatcherPattern(
                local_name=pattern,
                service_uuid=normalize_uuid_str("fff0"),
                connectable=True,
            )
            for pattern in ("ABC-*", "SOK-*", "NB-*", "Hoover")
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
        return "ffe1"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "ffe2"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        info: BMSInfo = await super()._fetch_device_info()
        self._exp_reply = BMS._EXP_REPLY[0xC0].copy()
        await self._await_msg(BMS._cmd(0xC0))
        info.update({"model": b2str(self._msg[0xF1][2:-1])})
        return info

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(BMS._HEAD_RESP):
            self._log.debug("incorrect SOF")
            return

        if len(data) != BMS._INFO_LEN:
            self._log.debug("incorrect frame length")
            return

        if not self._check_integrity(data, crc8, slice(None, -1), slice(-1, None)):
            return

        if data[1] == BMS._CELL_MSG_TYPE and BMS._CELL_MSG_TYPE in self._msg:
            # each part holds 4 cells, only accept the consecutive next part
            if data[2] != len(self._msg[BMS._CELL_MSG_TYPE]) // 4 or data[2] > BMS._MAX_CELL:
                self._log.debug("unexpected cell index %i", data[2])
                return
            self._msg[BMS._CELL_MSG_TYPE] = bytes(self._msg[BMS._CELL_MSG_TYPE][:-2] + data[2:])
        else:
            self._msg[data[1]] = bytes(data)

        self._exp_reply.discard(data[1])

        if not self._exp_reply:  # check if all expected replies are received
            self._msg_event.set()

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: int) -> bytes:
        """Assemble a ABC BMS command."""
        raise_if(0 <= cmd <= UINT8_MAX, ValueError, f"cmd must be in [0, 255], got {cmd}")
        frame = bytes([BMS._HEAD_CMD, cmd, 0x00, 0x00, 0x00])
        return frame + crc8(frame).to_bytes(1)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        self._msg.clear()
        self._exp_reply.clear()
        for cmd in (0xC1, 0xC2, 0xC4):
            self._exp_reply.update(BMS._EXP_REPLY[cmd])
            with contextlib.suppress(TimeoutError):
                await self._await_msg(BMS._cmd(cmd))

        # check all responses are here, 0xF9 is not mandatory (not all BMS report it)
        if not BMS._RESPS.issubset(self._msg.keys() | {0xF9}):
            self._log.debug("incomplete data set %s", self._msg.keys())
            raise BMSDataError

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, byteorder="little")
        return result | {
            "cell_voltages": BMS._decode_cells(
                self._msg[BMS._CELL_MSG_TYPE],
                CellDp(
                    values=(len(self._msg[BMS._CELL_MSG_TYPE]) - 4) // 2,
                    start=3,
                    byteorder="little",
                    size=2,
                ),
            )[::2],
            "temperatures": BMS._decode_temp(
                self._msg[0xF2],
                TempDp(start=5, values=result.get("temp_count", 0), byteorder="little"),
            ),
        }
