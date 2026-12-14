"""Module to support D-powercore smart BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from enum import IntEnum
from functools import lru_cache
import logging
from string import hexdigits
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample, TempSensor
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError, BMSError
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern


class _Cmd(IntEnum):
    """BMS operation codes."""

    UNLOCKACC = 0x32
    UNLOCKREJ = 0x33
    LEGINFO1 = 0x60
    LEGINFO2 = 0x61
    CELLVOLT = 0x62
    UNLOCK = 0x64
    UNLOCKED = 0x65
    GETINFO = 0xA0


class BMS(BaseBMS):
    """D-powercore smart BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "D-powercore", "model": "smart BMS"}
    _PAGE_LEN: Final[int] = 20
    _MIN_LEN: Final[int] = 8  # header, command, CRC, CR/LF
    _MAX_CELLS: Final[int] = 32
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 6, 2, False, lambda x: x / 10, _Cmd.LEGINFO1),
        BMSDp("current", 8, 2, True, lambda x: x / 10, _Cmd.LEGINFO1),
        BMSDp("battery_level", 14, 1, False, idx=_Cmd.LEGINFO1),
        BMSDp("cycle_charge", 12, 2, False, lambda x: x / 1000, _Cmd.LEGINFO1),
        BMSDp(
            "temperatures",
            12,
            2,
            False,
            lambda x: [TempSensor(round(x / 10 - 273.15, 3))],
            _Cmd.LEGINFO2,
        ),
        BMSDp("cell_count", 6, 1, False, lambda x: min(x, BMS._MAX_CELLS), _Cmd.CELLVOLT),
        BMSDp("cycles", 8, 2, False, idx=_Cmd.LEGINFO2),
        BMSDp("problem_code", 15, 1, False, lambda x: x & 0xFF, _Cmd.LEGINFO1),
    )
    _CMDS: Final = frozenset(_Cmd(field.idx) for field in _FIELDS)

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
        assert self._ble_device.name is not None  # required for unlock
        self._msg: dict[int, bytes] = {}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            {
                "local_name": pattern,
                "connectable": True,
            }
            for pattern in ("DXB-*", "TBA-*")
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
        return "fff4"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "fff3"

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Connect to the BMS and setup notification if not connected."""
        await super()._init_connection()

        # unlock BMS if not TBA version
        if self.name.startswith("TBA-"):
            return

        if not all(c in hexdigits for c in self.name[-4:]):
            self._log.debug("unable to unlock BMS")
            return

        pwd = int(self.name[-4:], 16)
        await self._await_msg(
            BMS._cmd(
                _Cmd.UNLOCK,
                bytes([(pwd >> 8) & 0xFF, pwd & 0xFF]),
            ),
            await_notify=False,
        )

    @override
    async def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        self._log.debug("RX BLE data: %s", data)

        if len(data) != BMS._PAGE_LEN:
            self._log.debug("invalid page length (%i)", len(data))
            return

        # ignore ACK responses
        if data[0] & 0x80:
            self._log.debug("ignoring ACK message")
            return

        page: Final[int] = data[1] >> 4
        if page == 1:
            self._frame.clear()

        self._frame.extend(data[2 : data[0] + 2])

        self._log.debug("(%s): %s", "start" if page == 1 else "cnt.", data)

        try:
            await self._await_msg(bytes([data[0] | 0x80]) + data[1:], await_notify=False)
        except (BMSError, BleakError) as exc:
            self._log.debug("acknowledge frame send failed (%s)", type(exc).__name__)

        if page == data[1] & 0xF:  # check if last page
            if len(self._frame) < BMS._MIN_LEN or not self._check_integrity(
                self._frame, BMS._crc, slice(3, -4), slice(-4, -2)
            ):
                self._frame.clear()
                self._msg = {}  # reset invalid data
                return

            self._msg[self._frame[3]] = bytes(self._frame)
            self._msg_event.set()

    @staticmethod
    def _crc(data: bytes | bytearray) -> int:
        return sum(data) + 8

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: _Cmd, data: bytes) -> bytes:
        frame: bytearray = bytearray([cmd.value, 0x00, 0x00]) + data
        checksum: Final[int] = BMS._crc(frame)
        frame = (
            bytearray(b"\x3a\x03\x05") + frame + checksum.to_bytes(2, byteorder="big") + b"\x0d\x0a"
        )
        frame = bytearray([len(frame) + 2, 0x11]) + frame
        frame.extend(bytes(BMS._PAGE_LEN - len(frame)))

        return bytes(frame)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        for request in BMS._CMDS:
            await self._await_msg(self._cmd(request, b""))

        if not BMS._CMDS.issubset(set(self._msg.keys())):
            self._log.debug("incomplete data set %s", self._msg.keys())
            raise BMSDataError

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg)
        result["cell_voltages"] = BMS._decode_cells(
            self._msg[_Cmd.CELLVOLT],
            cells=result.get("cell_count", 0),
            start=7,
        )

        self._msg.clear()
        return result
