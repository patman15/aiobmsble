"""Module to support Braun Power BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from contextlib import suppress
import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSLimits, BMSSample, Limit, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import BMSDp, BMSValue, LimitDp, MatcherPattern, b2str


class BMS(BaseBMS):
    """Braun Power BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Braun Power", "model": "smart BMS"}
    _HEAD: Final[bytes] = b"\x7b"  # header for responses
    _TAIL: Final[int] = 0x7D  # tail for command
    _MIN_LEN: Final[int] = 4  # minimum frame size
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("cell_count", 3, 1, False, idx=0x2),
        BMSDp("temp_count", 3, 1, False, idx=0x3),
        BMSDp("voltage", 5, 2, False, lambda x: x / 100, 0x1),
        BMSDp("current", 13, 2, True, lambda x: x / 100, 0x1),
        BMSDp("battery_level", 4, 1, False, idx=0x1),
        BMSDp("battery_health", 34, 1, False, idx=0x1),
        BMSDp("cycle_charge", 15, 2, False, lambda x: x / 100, 0x1),
        BMSDp("design_capacity", 17, 2, False, lambda x: x // 100, 0x1),
        BMSDp("cycles", 23, 2, False, idx=0x1),
        BMSDp("problem_code", 31, 2, False, idx=0x1),
        BMSDp("balancing_cells", 25, 2, False, idx=0x1),
    )
    _CMDS: Final = frozenset(field.idx for field in _FIELDS)
    _INIT_CMDS: Final = frozenset(
        {0x74, 0xF4, 0xF5}  # SW version  # BMS program version  # BMS boot version
    )
    _INFO_CMDS: Final = frozenset({0x0A, 0x0B})  # reported model, serial number
    # protection limit blocks: (command, payload length, threshold fields)
    _LIMIT_FIELDS: Final[tuple[tuple[int, int, tuple[LimitDp, ...]], ...]] = (
        (
            0x05,  # cell/pack over-/undervoltage: 12 words, cell [mV], pack [10 mV], delay [ms]
            24,
            (
                LimitDp(Limit.CELL_OVP, "trip", 0, scale=0.001),
                LimitDp(Limit.CELL_OVP, "release", 2, scale=0.001),
                LimitDp(Limit.CELL_OVP, "delay", 4, scale=0.001),
                LimitDp(Limit.CELL_UVP, "trip", 6, scale=0.001),
                LimitDp(Limit.CELL_UVP, "release", 8, scale=0.001),
                LimitDp(Limit.CELL_UVP, "delay", 10, scale=0.001),
                LimitDp(Limit.PACK_OVP, "trip", 12, scale=0.01),
                LimitDp(Limit.PACK_OVP, "release", 14, scale=0.01),
                LimitDp(Limit.PACK_OVP, "delay", 16, scale=0.001),
                LimitDp(Limit.PACK_UVP, "trip", 18, scale=0.01),
                LimitDp(Limit.PACK_UVP, "release", 20, scale=0.01),
                LimitDp(Limit.PACK_UVP, "delay", 22, scale=0.001),
            ),
        ),
        (
            0x06,  # charge/discharge temperature: 12 words, deciKelvin offset 2731, delay [ms]
            24,
            (
                LimitDp(Limit.CHARGE_OTP, "trip", 0, scale=0.1, offset=273.1),
                LimitDp(Limit.CHARGE_OTP, "release", 2, scale=0.1, offset=273.1),
                LimitDp(Limit.CHARGE_OTP, "delay", 4, scale=0.001),
                LimitDp(Limit.CHARGE_UTP, "trip", 6, scale=0.1, offset=273.1),
                LimitDp(Limit.CHARGE_UTP, "release", 8, scale=0.1, offset=273.1),
                LimitDp(Limit.CHARGE_UTP, "delay", 10, scale=0.001),
                LimitDp(Limit.DISCHARGE_OTP, "trip", 12, scale=0.1, offset=273.1),
                LimitDp(Limit.DISCHARGE_OTP, "release", 14, scale=0.1, offset=273.1),
                LimitDp(Limit.DISCHARGE_OTP, "delay", 16, scale=0.001),
                LimitDp(Limit.DISCHARGE_UTP, "trip", 18, scale=0.1, offset=273.1),
                LimitDp(Limit.DISCHARGE_UTP, "release", 20, scale=0.1, offset=273.1),
                LimitDp(Limit.DISCHARGE_UTP, "delay", 22, scale=0.001),
            ),
        ),
        (
            0x07,  # charge/discharge overcurrent: 6 words, current [10 mA], trip delay [ms], recovery delay
            12,
            (
                LimitDp(Limit.CHARGE_OCP, "trip", 0, scale=0.01),
                LimitDp(Limit.CHARGE_OCP, "delay", 2, scale=0.001),
                LimitDp(Limit.DISCHARGE_OCP, "trip", 6, scale=0.01),
                LimitDp(Limit.DISCHARGE_OCP, "delay", 8, scale=0.001),
            ),
        ),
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
        self._msg: dict[int, bytes] = {}
        self._exp_reply: tuple[int] = (0x01,)

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            MatcherPattern(
                local_name=pattern,
                service_uuid=BMS._uuid_services()[0],
                manufacturer_id=0x7B,
                connectable=True,
            )
            for pattern in ("HSKS-*", "BL-*", "KS-*", "Vanvolt-*")
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("ff00"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "ff01"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "ff02"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        for cmd in BMS._INIT_CMDS:
            self._exp_reply = (cmd,)
            await self._await_msg(BMS._cmd(cmd))
        info: BMSInfo = {
            "sw_version": ".".join(str(x) for x in self._msg[0xF4][3:6]),
            "hw_version": b2str(self._msg[0x74][3:-1]),
        }

        # identity replies are optional, an unset (empty or all-FF) reply is skipped
        if model := await self._fetch_optional_str(0x0A):
            info["model_id"] = model
        if serial := await self._fetch_optional_str(0x0B):
            info["serial_number"] = serial
        return info

    async def _fetch_optional_str(self, cmd: int) -> str:
        """Fetch an optional ASCII identity reply, return empty string if absent."""
        self._exp_reply = (cmd,)
        self._msg.pop(cmd, None)
        with suppress(TimeoutError):
            await self._await_msg(BMS._cmd(cmd))
        return b2str(self._msg.get(cmd, b"")[3:-1])

    @override
    async def _fetch_limits(self) -> BMSLimits:
        """Fetch the protection thresholds; each block is optional."""
        limits: BMSLimits = {}
        self._msg.clear()
        for cmd, length, fields in BMS._LIMIT_FIELDS:
            self._exp_reply = (cmd,)
            await self._await_msg(BMS._cmd(cmd))
            payload: bytes = self._msg.get(cmd, b"")[3:-1]
            if len(payload) != length:
                raise BMSDataError
            limits |= BMS._decode_limits(fields, payload)
        return limits

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Connect to the BMS and setup notification if not connected."""
        await super()._init_connection()
        await self._fetch_device_info()

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        # check if answer is a heading of valid response type
        if (
            data.startswith(BMS._HEAD)
            and len(self._frame) >= BMS._MIN_LEN
            and len(data) >= BMS._MIN_LEN
            and data[1]
            in {
                *BMS._CMDS,
                *BMS._INIT_CMDS,
                *BMS._INFO_CMDS,
                *(c for c, _, _ in BMS._LIMIT_FIELDS),
            }
            and len(self._frame) >= BMS._MIN_LEN + self._frame[2]
        ):
            self._frame.clear()

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if len(self._frame) < BMS._MIN_LEN or len(self._frame) < BMS._MIN_LEN + self._frame[2]:
            return

        if self._frame[0] != BMS._HEAD[0]:
            self._log.debug("incorrect SOF")
            self._frame.clear()
            return

        if self._frame[-1] != BMS._TAIL:
            self._log.debug("incorrect EOF")
            self._frame.clear()
            return

        if self._frame[1] not in self._exp_reply:
            self._log.debug("unexpected command 0x%02X", self._frame[1])
            self._frame.clear()
            return

        # check if response length matches expected length
        if len(self._frame) != BMS._MIN_LEN + self._frame[2]:
            self._log.debug("wrong data length (%i): %s", len(self._frame), self._frame)
            self._frame.clear()
            return

        self._msg[self._frame[1]] = bytes(self._frame)
        self._msg_event.set()

    @staticmethod
    def _cmd(cmd: int, data: bytes = b"") -> bytes:
        """Assemble a Braun Power BMS command."""
        assert len(data) <= 255, "data length must be a single byte."
        return bytes([*BMS._HEAD, cmd, len(data), *data, BMS._TAIL])

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        self._msg.clear()
        for cmd in BMS._CMDS:
            self._exp_reply = (cmd,)
            await self._await_msg(BMS._cmd(cmd))

        data: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg)
        data["cell_voltages"] = BMS._decode_cells(
            self._msg[0x2], cells=data.get("cell_count", 0), start=4
        )
        data["temperatures"] = BMS._decode_temp(
            self._msg[0x3],
            values=data.get("temp_count", 0),
            start=4,
            offset=2731,
            divider=10,
            types=(TSKind.CELL,) * data.get("temp_count", 0),
        )

        return data
