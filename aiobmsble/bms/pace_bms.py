"""Module to support PACEEX BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from enum import Enum
from functools import lru_cache
import logging
from typing import ClassVar, Final, cast, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample, PackSample, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import BMSDp, BMSPackValue, BMSValue, MatcherPattern, b2str, crc_modbus


class BMS(BaseBMS):
    """PACEEX BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "PeiCheng Technology", "model": "PACEEX Smart BMS"}

    class _Cmd(bytes, Enum):
        SERIAL = b"\x00\x00\x00\x02\x00\x00"
        VERSIONS = b"\x00\x00\x00\x01\x00\x00"
        SYS_INFO = b"\x00\x00\x0a\x00\x00\x00"
        PACK_INFO = b"\x00\x00\x0a\x01\x00\x00"
        CELL_INFO = b"\x00\x00\x0a\x02\x00\x00"
        BALANCE = b"\x00\x00\x0a\x03\x00\x00"

    _HEAD: Final[bytes] = b"\x9a"
    _TAIL: Final[bytes] = b"\x9d"
    _FRM_TYPE: Final[slice] = slice(1, 7)
    _MIN_LEN: Final[int] = 11  # minimal frame length
    _CELL_POS: Final[int] = 12  # position of first cell voltage
    _BAL_POS: Final[int] = 14  # position of balancing bit mask (LE, bit0 = cell 1)
    _HWV_POS: Final[int] = 65
    _SWV_POS: Final[int] = 10
    _SYS_TEMP_POS: Final[int] = 53  # max/min cell temperature in 0x0a00 reply
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("current", 1, 4, True, lambda x: x / 100),
        BMSDp("voltage", 5, 4, False, lambda x: x / 100),
        BMSDp("cycle_charge", 9, 4, False, lambda x: x / 100),
        BMSDp("design_capacity", 17, 4, False, lambda x: x // 100),
        BMSDp("battery_level", 21, 1, False),
        BMSDp("battery_health", 22, 1, False),
        BMSDp("pack_count", 0, 1, False),
        BMSDp("cycles", 23, 4, False),
    )
    _PFIELDS: Final[tuple[BMSDp[BMSPackValue], ...]] = (  # pack values, 0x0a01 reply
        BMSDp("current", 1, 2, True, lambda x: x / 100),
        BMSDp("voltage", 3, 2, False, lambda x: x / 100),
        BMSDp("cycle_charge", 5, 2, False, lambda x: x / 100),
        BMSDp("design_capacity", 9, 2, False, lambda x: x // 100),
        BMSDp("battery_level", 11, 1, False),
        BMSDp("battery_health", 12, 1, False),
        BMSDp("cycles", 13, 2, False),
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
        self._valid_reply: bytes = b""  # expected reply type
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return ({"local_name": "PC-????", "connectable": True},)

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
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""

        result: BMSInfo = BMSInfo()
        await self._await_msg(self._cmd(BMS._Cmd.SERIAL))
        length: int = self._msg[8]
        result["serial_number"] = b2str(self._msg[9 : 9 + length])
        await self._await_msg(self._cmd(BMS._Cmd.VERSIONS))
        if len(self._msg) < BMS._HWV_POS:
            raise BMSDataError
        result["sw_version"] = b2str(
            self._msg[BMS._SWV_POS : BMS._SWV_POS + self._msg[BMS._SWV_POS - 1]]
        )
        result["hw_version"] = b2str(
            self._msg[BMS._HWV_POS : BMS._HWV_POS + self._msg[BMS._HWV_POS - 1]]
        )
        return result

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(BMS._HEAD):
            self._log.debug("incorrect SOF")
            return

        if len(data) < BMS._MIN_LEN or len(data) != BMS._MIN_LEN + data[7]:
            self._log.debug("incorrect frame length")
            return

        if not self._check_integrity(data, crc_modbus, slice(None, -3), slice(-3, -1)):
            return

        if memoryview(data[BMS._FRM_TYPE]) != memoryview(self._valid_reply):
            self._log.debug("unexpected response")
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: bytes, data: bytes = b"") -> bytes:
        """Assemble a Pace BMS command."""
        frame: bytearray = bytearray(BMS._HEAD) + cmd + len(data).to_bytes(1) + data
        frame.extend(int.to_bytes(crc_modbus(frame), 2, byteorder="big") + BMS._TAIL)
        return bytes(frame)

    @override
    async def _await_msg(
        self,
        data: bytes,
        char: int | str | None = None,
        *,
        await_notify: bool = True,
        max_size: int = 0,
    ) -> None:
        """Send data to the BMS and wait for valid reply notification."""

        self._valid_reply = data[BMS._FRM_TYPE]  # expected reply type
        await super()._await_msg(data, char, await_notify=await_notify, max_size=max_size)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(BMS._cmd(BMS._Cmd.PACK_INFO, b"\x01\x01"))
        pack: PackSample = BMS._decode_pack(BMS._PFIELDS, self._msg, start=8)
        await self._await_msg(BMS._cmd(BMS._Cmd.CELL_INFO, b"\x01\x01"))
        if len(self._msg) < BMS._CELL_POS:
            raise BMSDataError
        pack["cell_count"] = self._msg[BMS._CELL_POS - 1]
        pack["cell_voltages"] = BMS._decode_cells(
            self._msg, cells=pack["cell_count"], start=BMS._CELL_POS, gap=2
        )
        pack["temperatures"] = BMS._decode_temp(
            self._msg,
            values=6,
            start=14,
            gap=2,
            signed=False,
            offset=2731,
            divider=10,
            types=(TSKind.CELL,) * 4 + (TSKind.MOSFET, TSKind.AMBIENT),
        )
        await self._await_msg(BMS._cmd(BMS._Cmd.SYS_INFO))
        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, start=8)
        result["temperatures"] = BMS._decode_temp(
            self._msg,
            values=2,
            start=BMS._SYS_TEMP_POS,
            gap=2,
            signed=False,
            offset=2731,
            divider=10,
            types=(TSKind.CELL_MAX, TSKind.CELL_MIN),
        )
        await self._await_msg(BMS._cmd(BMS._Cmd.BALANCE, b"\x01\x01"))
        result["balancing_cells"] = int.from_bytes(
            self._msg[BMS._BAL_POS : BMS._BAL_POS + 2], byteorder="little"
        )
        if not result.get("pack_count"):  # zero on all packs except the master
            result |= cast(BMSSample, pack)  # overwrite if pack is individual device
        else:
            result["packs"] = [pack]
        return result
