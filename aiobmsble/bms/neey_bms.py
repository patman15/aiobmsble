"""Module to support Neey smart BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Callable
from functools import lru_cache
import logging
from math import isfinite
from struct import error as StructError, unpack_from
from typing import Any, ClassVar, Final, Literal, NamedTuple, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import (
    BMSConfig,
    BMSInfo,
    BMSSample,
    PrbType as PT,
    Severity as SV,
    TempSensor,
    TSKind,
)
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import BMSPrbDef, BMSValue, MatcherPattern, b2str, crc_sum


class BMS(BaseBMS):
    """Neey smart BMS class implementation."""

    type FieldList = tuple[tuple[BMSValue, int, str, Callable[[int], Any]], ...]

    class Dp(NamedTuple):
        """Representation of main BMS data point."""

        key: BMSValue
        pos: int  # position within the message
        fmt: str  # type conversion
        fct: Callable[[int], Any] = lambda x: x  # conversion function (default do nothing)
        idx: int = -1  # array index containing the message to be parsed

    @staticmethod
    def _rnd3(data: float) -> float:
        return round(data, 3)

    @staticmethod
    def _filter_problem(value: int) -> int:
        return value if value in BMS._PRB_CODES else 0

    @staticmethod
    def _is_balancing(value: int) -> bool:
        return value == BMS._BALANCE

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Neey", "model": "Balancer"}
    _BT_MODULE_MSG: Final = b"\x41\x54\x0d\x0a"  # AT\r\n from BLE module
    _HEAD_RSP: Final = b"\x55\xaa\x11\x01"  # start, dev addr, read cmd
    _HEAD_CMD: Final = b"\xaa\x55\x11\x01"  # cmd header (endianness!)
    _TAIL: Final[int] = 0xFF  # end of message
    _TYPE_POS: Final[int] = 4  # frame type is right after the header
    _BALANCE: Final[int] = 0x5
    _MIN_FRAME: Final[int] = 10  # header length
    _FIELDS: Final[tuple[Dp, ...]] = (
        Dp("voltage", 201, "<f", _rnd3),
        Dp("delta_cell_voltage", 209, "<f", _rnd3),
        Dp("problem_code", 216, "B", _filter_problem),
        Dp("balancer", 216, "B", _is_balancing),
        Dp("balance_current", 218, "<f", _rnd3),
        Dp("current", 222, "<f", _rnd3),
        Dp("design_capacity", 242, "<f", int),
        Dp("cycle_charge", 246, "<f", _rnd3),
        Dp("battery_level", 250, "<f", _rnd3),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(0xFF, PT.OTHER, SV.FAULT, value=0x01, text="Wrong cell count"),
        BMSPrbDef(0xFF, PT.OTHER, SV.FAULT, value=0x03, text="AcqLine Res exceed"),
        BMSPrbDef(0xFF, PT.PACK_UV, SV.PROTECT, value=0x07),
        BMSPrbDef(0xFF, PT.SYSTEM_OT, SV.PROTECT, value=0x08),
        BMSPrbDef(0xFF, PT.COMM_FAILURE, SV.FAULT, value=0x09, text="Host fails"),
        BMSPrbDef(
            0xFF,
            PT.OTHER,
            SV.INFO,
            value=0x0A,
            text="Low battery voltage - balancing stopped",
        ),
        BMSPrbDef(
            0xFF,
            PT.OTHER,
            SV.INFO,
            value=0x0B,
            text="Temperature too high - balancing stopped",
        ),
    )
    _PRB_CODES: Final[frozenset[int]] = frozenset(d.value for d in _PROBLEMS if d.value is not None)
    _FIELDS_v1: Final[tuple[Dp, ...]] = (
        *_FIELDS[:4],
        Dp("balance_current", 217, "<f", _rnd3),
    )

    @override
    def __init__(
        self,
        ble_device: BLEDevice,
        *,
        config: BMSConfig | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize private BMS members."""
        super().__init__(ble_device, config=config, logger=logger)
        self._bms_info: dict[str, str] = {}
        self._exp_len: int = BMS._MIN_FRAME
        self._msg: bytes = b""
        self._proto: str = "v1"
        self._valid_reply: int = 0x02

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            {
                "local_name": pattern,
                "service_uuid": normalize_uuid_str("fee7"),
                "connectable": True,
            }
            for pattern in ("EK-*", "GW-*")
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
        return "ffe1"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        self._valid_reply = 0x01
        await self._await_msg(self._cmd(b"\x01"))
        self._valid_reply = 0x02
        if (model := b2str(self._msg[8:24])).startswith("EK-B"):
            self._proto = "v2"

        return {
            "model": model,
            "hw_version": b2str(self._msg[24:32]),
            "sw_version": b2str(self._msg[32:40]),
        }

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Initialize RX/TX characteristics and protocol state."""
        await super()._init_connection(char_notify)
        await self._fetch_device_info()
        self._valid_reply = 0x02  # cell information

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Retrieve BMS data update."""

        if (
            len(self._frame) >= self._exp_len or not self._frame.startswith(BMS._HEAD_RSP)
        ) and data.startswith(BMS._HEAD_RSP):
            self._frame.clear()
            self._exp_len = max(
                int.from_bytes(data[6:8], byteorder="little", signed=False),
                BMS._MIN_FRAME,
            )

        self._frame.extend(data)

        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        # verify that data is long enough
        if len(self._frame) < self._exp_len:
            return

        if not self._frame.startswith(BMS._HEAD_RSP):
            self._log.debug("incorrect SOF")
            self._frame.clear()
            return

        # trim message in case oversized
        if len(self._frame) > self._exp_len:
            self._log.debug("wrong data length (%i): %s", len(self._frame), self._frame)
            del self._frame[self._exp_len :]

        if self._frame[-1] != BMS._TAIL:
            self._log.debug("incorrect EOF")
            self._frame.clear()
            return

        # check that message type is expected
        if self._frame[BMS._TYPE_POS] != self._valid_reply:
            self._log.debug(
                "unexpected message type 0x%X (length %i): %s",
                self._frame[BMS._TYPE_POS],
                len(self._frame),
                self._frame,
            )
            return

        if not self._check_integrity(self._frame, crc_sum, slice(None, -2), slice(-2, -1)):
            self._frame.clear()
            return

        self._msg = bytes(self._frame)
        self._msg_event.set()

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: bytes, reg: int = 0, value: list[int] | None = None) -> bytes:
        """Assemble a Neey BMS command."""
        value = [] if value is None else value
        assert len(value) <= 11
        frame: bytearray = bytearray(  # 0x14 frame length
            [*BMS._HEAD_CMD, cmd[0], reg & 0xFF, 0x14, *value]
        ) + bytes(11 - len(value))
        frame.extend(bytes([crc_sum(frame), BMS._TAIL]))
        return bytes(frame)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        if not self._msg_event.is_set() or self._msg[4] != 0x02:
            # request cell info (only if data is not constantly published)
            self._log.debug("requesting cell info")
            await self._await_msg(data=BMS._cmd(b"\x02"))

        try:
            data: BMSSample = self._conv_data(
                (BMS._FIELDS if self._proto == "v2" else BMS._FIELDS_v1), self._msg
            )
            data["temperatures"] = (
                BMS._decode_temp(self._msg, values=4, start=226)
                if self._proto == "v2"
                else BMS._decode_temp(self._msg, values=2, start=221)
            )

            data["cell_voltages"] = BMS._decode_cells(
                self._msg, cells=24, start=9, byteorder="little", size=4
            )
        except StructError as exc:
            raise BMSDataError from exc
        finally:
            self._msg_event.clear()  # clear event for next update

        return data

    @staticmethod
    @override
    def _decode_cells(
        data: bytes,
        *,
        cells: int,
        start: int,
        size: int = 4,
        gap: int = 0,
        byteorder: Literal["little", "big"] = "little",
        divider: int = 1,
    ) -> list[float]:
        """Parse cell voltages from message."""
        return [
            round(value, 3)
            for idx in range(cells)
            if (value := unpack_from("<f", data, start + idx * size)[0])
        ]

    @staticmethod
    @override
    def _decode_temp(
        data: bytes,
        *,
        start: int,
        values: int = 1,
        size: int = 4,
        gap: int = 0,
        byteorder: Literal["little", "big"] = "little",
        signed: bool = True,
        offset: float = 0,
        divider: int = 1,
        types: tuple[TSKind, ...] = (),
    ) -> list[TempSensor]:
        return [
            TempSensor(round(unpack_from("<f", data, start + idx * size)[0], 2))
            for idx in range(values)
        ]

    @staticmethod
    def _conv_data(fields: tuple[Dp, ...], data: bytes) -> BMSSample:
        """Return BMS data from status message."""
        result: BMSSample = {}
        for field in fields:
            # NaN and inf cannot be converted to integers
            if isfinite(value := unpack_from(field.fmt, data, field.pos)[0]):
                result[field.key] = field.fct(value)

        return result
