"""Module to support RoyPow BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern


class BMS(BaseBMS):
    """RoyPow BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "RoyPow", "model": "smart BMS"}
    _HEAD: Final[bytes] = b"\xea\xd1\x01"
    _TAIL: Final[int] = 0xF5
    _BT_MODULE_MSG: Final[bytes] = b"AT+STAT\r\n"  # AT cmd from BLE module
    _MIN_LEN: Final[int] = len(_HEAD) + 1
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("battery_level", 7, 1, False, idx=0x4),
        BMSDp("voltage", 47, 2, False, lambda x: x / 100, 0x4),
        BMSDp(
            "current",
            6,
            3,
            False,
            lambda x: (x & 0xFFFF) * (-1 if (x >> 16) & 0x1 else 1) / 100,
            0x3,
        ),
        BMSDp("problem_code", 9, 3, False, idx=0x3),
        BMSDp(
            "cycle_charge",
            24,
            4,
            False,
            lambda x: ((x & 0xFFFF0000) | (x & 0xFF00) >> 8 | (x & 0xFF) << 8) / 1000,
            0x4,
        ),
        BMSDp("runtime", 30, 2, False, lambda x: x * 60, 0x4),
        BMSDp("temp_count", 13, 1, False, idx=0x3),
        BMSDp("cycles", 9, 2, False, idx=0x4),
        BMSDp("charge_mosfet", 24, 1, False, lambda x: bool(x & 0x4), 0x3),
        BMSDp("discharge_mosfet", 24, 1, False, lambda x: bool(x & 0x2), 0x3),
    )
    _CMDS: Final = frozenset(field.idx for field in _FIELDS) | {0x2}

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
        self._msg: dict[int, bytes] = {}
        self._exp_len: int = 0

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            {
                "local_name": pattern,
                "service_uuid": BMS._uuid_services()[0],
                "connectable": True,
            }
            for pattern in (" [BS]12*", " [BS]24*", " UT*")
        )  # OUI "12:" is private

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
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        if not (data := data.removeprefix(BMS._BT_MODULE_MSG)):
            self._log.debug("filtering AT cmd")
            return

        if (
            data.startswith(BMS._HEAD)
            and not self._frame.startswith(BMS._HEAD)
            and len(data) > len(BMS._HEAD)
        ):
            self._exp_len = data[len(BMS._HEAD)]
            self._frame.clear()

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if not self._frame.startswith(BMS._HEAD):
            self._frame.clear()
            return

        # verify that data is long enough
        if len(self._frame) < BMS._MIN_LEN + self._exp_len:
            return

        end_idx: Final[int] = BMS._MIN_LEN + self._exp_len - 1
        if self._frame[end_idx] != BMS._TAIL:
            self._log.debug("incorrect EOF")
            self._frame.clear()
            return

        if not self._check_integrity(
            self._frame,
            BMS._crc,
            slice(len(BMS._HEAD), end_idx - 1),
            slice(end_idx - 1, end_idx),
        ):
            self._frame.clear()
            return

        self._msg[self._frame[5]] = bytes(self._frame)
        self._frame.clear()
        self._msg_event.set()

    @staticmethod
    def _crc(frame: bytes | bytearray) -> int:
        """Calculate XOR of all frame bytes."""
        crc: int = 0
        for b in frame:
            crc ^= b
        return crc

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: bytes) -> bytes:
        """Assemble a RoyPow BMS command."""
        data: Final[bytes] = bytes([len(cmd) + 2, *cmd])
        return BMS._HEAD + data + bytes([BMS._crc(data), BMS._TAIL])

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        self._frame.clear()
        self._msg.clear()
        for cmd in BMS._CMDS:
            await self._await_msg(BMS._cmd(bytes([0xFF, cmd])))

        if not BMS._CMDS.issubset(self._msg.keys()):
            self._log.debug("incomplete data set %s", self._msg.keys())
            raise BMSDataError

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg)

        # remove remaining runtime if battery is charging
        if result.get("runtime") == 0xFFFF * 60:
            result.pop("runtime", None)

        result["cell_voltages"] = BMS._decode_cells(
            self._msg.get(0x2, b""),
            cells=max(0, (len(self._msg.get(0x2, b"")) - 11) // 2),
            start=9,
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg.get(0x3, b""),
            values=result.get("temp_count", 0),
            start=14,
            size=1,
            signed=False,
            offset=40,
        )

        return result
