"""Module to support LiTime smart shunt.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from enum import IntEnum
from functools import lru_cache
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic

from aiobmsble import BMSInfo, BMSSample, TSKind
from aiobmsble._validation import ensure
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, GattDef, MatcherPattern, TempDp, b2str


class BMS(BaseBMS):
    """LiTime smart shunt implementation."""

    class Cmd(IntEnum):
        """Command IDs."""

        LIVE = 0xFB
        SN = 0xF8
        CONFIG = 0xFE
        UNKNOWN_FC = 0xFC
        UNKNOWN_F6 = 0xF6
        UNKNOWN_F4 = 0xF4

    INFO: ClassVar[BMSInfo] = {"manufacturer": "LiTime", "model": "500A smart shunt"}
    GATT: ClassVar[GattDef] = GattDef(services=("ffe0",), rx="ffe1", tx="ffe2")
    _HEAD_LEN: Final[int] = 2  # command ID and argument
    _CMD_ARG: Final[int] = 0x01  # second byte of every command and its reply
    # reply length including the command echo, replies have neither length field nor checksum
    _FRAME_LEN: Final[dict[int, int]] = {
        Cmd.LIVE: 24,
        Cmd.UNKNOWN_FC: 41,
        Cmd.SN: 31,
        Cmd.CONFIG: 32,
        Cmd.UNKNOWN_F6: 98,
        Cmd.UNKNOWN_F4: 122,
    }
    _QUERIES: Final[tuple[Cmd, ...]] = (  # all but SN
        Cmd.LIVE,
        Cmd.UNKNOWN_FC,
        Cmd.CONFIG,
        Cmd.UNKNOWN_F6,
        Cmd.UNKNOWN_F4,
    )
    _SN_POS: Final[int] = 4  # serial number follows the echo and two unidentified bytes

    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("current", 2, 2, False, lambda x: x / 100, Cmd.LIVE),
        BMSDp("voltage", 4, 2, False, lambda x: x / 100, Cmd.LIVE),
        BMSDp("cycle_charge", 12, 4, False, lambda x: x / 1000, Cmd.LIVE),
        BMSDp("battery_charging", 21, 1, False, lambda x: x == 1, Cmd.LIVE),
        BMSDp("battery_level", 22, 1, False, idx=Cmd.LIVE),
        BMSDp("design_capacity", 2, 2, False, lambda x: x // 10, Cmd.CONFIG),
    )

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._exp_cmd: int = 0  # command ID of the awaited reply
        self._msg: dict[int, bytes] = {}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            MatcherPattern(
                local_name="L-S500A*",
                service_uuid=BMS.GATT.services[0],
                manufacturer_id=0x585A,
                connectable=True,
            ),
        )

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        await self._query(BMS.Cmd.SN)
        return BMSInfo(serial_number=b2str(self._msg[BMS.Cmd.SN][BMS._SN_POS :]))

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if data.startswith(bytes([self._exp_cmd, BMS._CMD_ARG])):
            self._frame.clear()  # (re-)sent reply, drop remains of an incomplete one

        # replies are a byte stream, one notification can hold parts of several replies
        self._frame.extend(data)
        dropped: int = 0
        while len(self._frame) >= BMS._HEAD_LEN:
            cmd: int = self._frame[0]
            exp_len: int = BMS._FRAME_LEN.get(cmd, 0)
            if not exp_len or self._frame[1] != BMS._CMD_ARG:
                del self._frame[:1]
                dropped += 1
                continue

            if len(self._frame) < exp_len:
                break

            self._msg[cmd] = bytes(self._frame[:exp_len])
            del self._frame[:exp_len]
            if cmd == self._exp_cmd:
                self._msg_event.set()

        if dropped:
            self._log.debug("incorrect SOF, dropped %i bytes", dropped)

    @staticmethod
    @lru_cache(maxsize=len(_FRAME_LEN))
    def _cmd(cmd: int) -> bytes:
        """Assemble a LiTime smart shunt command."""
        ensure(cmd in BMS._FRAME_LEN, ValueError, f"unsupported command: {cmd}")
        return bytes([cmd, BMS._CMD_ARG])

    async def _query(self, cmd: Cmd) -> None:
        """Send a command and wait for its reply."""
        self._frame.clear()  # drop remains of previous replies
        self._exp_cmd = cmd
        await self._await_msg(BMS._cmd(cmd))

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        for cmd in BMS._QUERIES:
            await self._query(cmd)

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg)
        result["temperatures"] = BMS._decode_temp(
            self._msg[BMS.Cmd.LIVE],
            TempDp(start=20, size=1, signed=False, offset=20, types=(TSKind.AMBIENT,)),
        )
        if (current := result.get("current")) and not result.get("battery_charging"):
            result["current"] = -current
        return result
