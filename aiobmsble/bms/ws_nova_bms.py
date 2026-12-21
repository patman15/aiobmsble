"""Module to support Wattstunde Nova BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
from string import hexdigits
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, PrbType as PT
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSPrbDef, BMSValue, CellDp, MatcherPattern, TempDp, b2str


class BMS(BaseBMS):
    """Wattstunde Nova Core BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Wattstunde", "model": "Nova Core"}
    _HEAD: Final[bytes] = b"\x3a"  # beginning of frame
    _TAIL: Final[bytes] = b"\x7e"  # end of frame
    _MIN_LEN: Final[int] = 236  # minimum Caratec frame length
    _PRB_MASK: Final[int] = 0x0FFC
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp(
            "current",
            10,
            4,
            False,
            lambda x: (x & 0x7FFFFFFF) / 1000 * (-1 if x >> 31 else 1),
        ),
        BMSDp("voltage", 18, 2, False, lambda x: x / 1000),
        BMSDp("cycles", 23, 2, False),
        BMSDp("battery_level", 25, 1, False),
        BMSDp("design_capacity", 26, 4, False, lambda x: x // 1000),
        BMSDp("cycle_charge", 30, 4, False, lambda x: x / 1000),
        BMSDp("heater", 64, 4, False, bool),
        BMSDp("problem_code", 0, 2, False, lambda x: x & BMS._PRB_MASK),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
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
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            MatcherPattern(oui=pattern, service_uuid=BMS._uuid_services()[0], connectable=True)
            for pattern in ("60:6E:41", "10:23:81")
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("FFF0"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "FFF1"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "FFF1"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        await self._await_msg(self._cmd(b"\x30\x31\x35\x31\x35\x30\x30\x30\x30\x45\x46\x45"))
        self._msg_event.clear()
        return BMSInfo(serial_number=b2str(self._msg[91:107]))

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""

        if data.startswith(BMS._HEAD):
            self._frame.clear()

        self._frame.extend(data)

        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if not self._frame.startswith(BMS._HEAD) or len(self._frame) > BMS._BLE_MAX_ATTR_SIZE:
            self._log.debug("invalid frame")
            self._frame.clear()
            return

        tail_idx: Final[int] = self._frame.find(BMS._TAIL)
        if tail_idx < 0:
            return

        if any(self._frame[tail_idx + 1 :]):
            self._log.debug("invalid frame padding")
            self._frame.clear()
            return

        if not self._frame[tail_idx - 1] and len(self._frame) > tail_idx:
            tail_suffix: bytearray = self._frame[tail_idx:]
            del self._frame[tail_idx - 1 :]
            self._frame.extend(tail_suffix.replace(b"\x00", b""))

        if len(self._frame) % 2 or len(self._frame) < BMS._MIN_LEN:
            self._log.debug("incorrect frame length (%i)", len(self._frame))
            return

        if not all(chr(c) in hexdigits for c in self._frame[1:-1]):
            self._log.debug("incorrect frame encoding")
            self._frame.clear()
            return

        _key: Final[int] = int(self._frame[7:9], 16)
        _dec = bytes(b ^ _key for b in bytes.fromhex(self._frame[1:-3].decode("ascii")))
        # incoming frames seem to have invalid checksum, thus not checked here

        if not _dec.startswith(b"\x01\x54"):
            self._log.debug("incorrect frame type")
            self._frame.clear()
            return

        self._msg = _dec
        self._msg_event.set()

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: bytes) -> bytes:
        """Assemble a Wattstunde Nova BMS command frame."""
        return BMS._HEAD + cmd + BMS._TAIL

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        if not self._msg_event.is_set():
            self._log.debug("requesting BMS data")
            await self._await_msg(self._cmd(b"\x30\x31\x35\x31\x35\x30\x30\x30\x30\x45\x46\x45"))

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, start=44)
        result["cell_voltages"] = BMS._decode_cells(self._msg, CellDp(values=16, start=12))
        result["temperatures"] = BMS._decode_temp(
            self._msg, TempDp(start=48, values=4, size=1, signed=False, offset=40)
        )
        self._msg_event.clear()
        return result
