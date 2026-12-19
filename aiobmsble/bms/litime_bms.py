"""Module to support LiTime smart shunt.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern, b2str


class BMS(BaseBMS):
    """LiTime smart shunt implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "LiTime", "model": "500A smart shunt"}
    _HEAD_LEN: Final[int] = 2  # command ID and argument
    _CMD_ARG: Final[int] = 0x01  # second byte of every command and its reply
    _CMD_LIVE: Final[int] = 0xFB
    _CMD_MODEL: Final[int] = 0xF8
    # reply length including the command echo, replies have neither length field nor checksum
    _FRAME_LEN: Final[dict[int, int]] = {
        _CMD_LIVE: 24,
        0xFC: 41,
        _CMD_MODEL: 31,
        0xFE: 32,
        0xF6: 98,
        0xF4: 122,
    }
    _QUERIES: Final[tuple[int, ...]] = (_CMD_LIVE, 0xFC, 0xFE, 0xF6, 0xF4)  # all but model
    _MODEL_POS: Final[int] = 4  # model string follows the echo and two unidentified bytes

    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 2, 4, False, lambda x: x / 100, _CMD_LIVE),
        BMSDp("battery_level", 22, 1, False, idx=_CMD_LIVE),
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
                service_uuid=BMS._uuid_services()[0],
                manufacturer_id=0x585A,
                connectable=True,
            ),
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
        await self._query(BMS._CMD_MODEL)
        return BMSInfo(model=b2str(self._msg[BMS._CMD_MODEL][BMS._MODEL_POS :]))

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
        assert cmd in BMS._FRAME_LEN
        return bytes([cmd, BMS._CMD_ARG])

    async def _query(self, cmd: int) -> None:
        """Send a command and wait for its reply."""
        self._frame.clear()  # drop remains of previous replies
        self._exp_cmd = cmd
        await self._await_msg(BMS._cmd(cmd))

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        for cmd in BMS._QUERIES:
            await self._query(cmd)

        return BMS._decode_data(BMS._FIELDS, self._msg)
