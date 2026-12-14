"""Module to support Humsienk BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import (
    BMSConfig,
    BMSInfo,
    BMSLimits,
    BMSSample,
    Limit,
    PrbType as PT,
    Severity as SV,
    TSKind,
)
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSPrbDef, BMSValue, LimitDp, MatcherPattern, b2str, crc_sum


class BMS(BaseBMS):
    """Humsienk BMS implementation.

    Protocol verified against a live device. See docs/humsienk_bms.md for
    the full register map, frame format, and bit-level field definitions.
    """

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Humsienk", "model": "BMC"}
    _HEAD: Final[bytes] = b"\xaa"  # beginning of frame
    _MIN_LEN: Final[int] = 5  # minimal frame len
    _PRB_MASK: Final[int] = 0xFF7F7F7F  # bits 7, 15, 23 are charge FET, heater, discharge FET
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 3, 4, False, lambda x: x / 1000, 0x21),
        BMSDp("current", 7, 4, True, lambda x: x / 1000, 0x21),
        BMSDp("battery_level", 11, 1, False, idx=0x21),
        BMSDp("battery_health", 12, 1, False, idx=0x21),
        BMSDp("cycle_charge", 13, 4, False, lambda x: x / 1000, 0x21),
        BMSDp("design_capacity", 17, 4, False, lambda x: round(x / 1000), 0x21),
        BMSDp("cycles", 21, 2, False, idx=0x21),
        BMSDp("charge_mosfet", 7, 1, False, lambda x: bool(x & 0x80), 0x20),
        BMSDp("heater", 8, 1, False, lambda x: bool(x & 0x80), 0x20),
        BMSDp("discharge_mosfet", 9, 1, False, lambda x: bool(x & 0x80), 0x20),
        BMSDp("balancing_cells", 11, 3, False, idx=0x20),  # bit 0 = cell 1
        BMSDp("problem_code", 7, 4, False, lambda x: x & BMS._PRB_MASK, 0x20),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(1 << 0, PT.CHARGE_OC),
        BMSPrbDef(1 << 1, PT.CHARGE_OT),
        BMSPrbDef(1 << 2, PT.CHARGE_UT),
        BMSPrbDef(1 << 3, PT.CELL_OV),
        BMSPrbDef(1 << 4, PT.PACK_OV),
        BMSPrbDef(1 << 5, PT.AFE_FAILURE),
        BMSPrbDef(1 << 6, PT.OTHER, SV.INFO, text="Charging stopped"),
        BMSPrbDef(1 << 8, PT.CHARGE_OC, SV.WARN),
        BMSPrbDef(1 << 9, PT.CHARGE_OT, SV.WARN),
        BMSPrbDef(1 << 10, PT.CHARGE_UT, SV.WARN),
        BMSPrbDef(1 << 11, PT.CELL_OV, SV.WARN),
        BMSPrbDef(1 << 12, PT.PACK_OV, SV.WARN),
        BMSPrbDef(1 << 13, PT.CELL_IMBALANCE, SV.WARN),
        BMSPrbDef(1 << 14, PT.CELL_IMBALANCE, SV.PROTECT),
        BMSPrbDef(1 << 16, PT.DISCHARGE_OC),
        BMSPrbDef(1 << 17, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 18, PT.DISCHARGE_UT),
        BMSPrbDef(1 << 19, PT.CELL_UV),
        BMSPrbDef(1 << 20, PT.SHORT_CIRCUIT),
        BMSPrbDef(1 << 21, PT.PACK_UV),
        BMSPrbDef(1 << 22, PT.OTHER, SV.INFO, text="Discharging stopped"),
        BMSPrbDef(1 << 24, PT.DISCHARGE_OC, SV.WARN),
        BMSPrbDef(1 << 25, PT.DISCHARGE_OT, SV.WARN),
        BMSPrbDef(1 << 26, PT.DISCHARGE_UT, SV.WARN),
        BMSPrbDef(1 << 27, PT.CELL_UV, SV.WARN),
        BMSPrbDef(1 << 28, PT.PACK_UV, SV.WARN),
        BMSPrbDef(1 << 29, PT.FET_OT, SV.WARN),
        BMSPrbDef(1 << 30, PT.FET_OT),
        BMSPrbDef(1 << 31, PT.OTHER, SV.INFO, text="Pre-discharge MOSFET on"),
    )
    # offsets within the 0x58 configuration payload, temperatures in deciKelvin
    _LIMIT_FIELDS: Final[tuple[LimitDp, ...]] = (
        LimitDp(Limit.CELL_OVP, "trip", 4, scale=0.001),
        LimitDp(Limit.CELL_OVP, "release", 6, scale=0.001),
        LimitDp(Limit.CELL_UVP, "trip", 10, scale=0.001),
        LimitDp(Limit.CELL_UVP, "release", 12, scale=0.001),
        LimitDp(Limit.CHARGE_OCP, "trip", 16, scale=0.1),
        LimitDp(Limit.DISCHARGE_OCP, "trip", 20, scale=0.1),  # level 1
        LimitDp(Limit.CHARGE_OTP, "trip", 28, scale=0.1, offset=273.1),
        LimitDp(Limit.CHARGE_OTP, "release", 30, scale=0.1, offset=273.1),
        LimitDp(Limit.CHARGE_UTP, "trip", 32, scale=0.1, offset=273.1),
        LimitDp(Limit.CHARGE_UTP, "release", 34, scale=0.1, offset=273.1),
        LimitDp(Limit.DISCHARGE_OTP, "trip", 36, scale=0.1, offset=273.1),
        LimitDp(Limit.DISCHARGE_OTP, "release", 38, scale=0.1, offset=273.1),
        LimitDp(Limit.DISCHARGE_UTP, "trip", 40, scale=0.1, offset=273.1),
        LimitDp(Limit.DISCHARGE_UTP, "release", 42, scale=0.1, offset=273.1),
    )
    _CMDS: Final = frozenset({b"\x20", b"\x21", b"\x22"})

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
        self._valid_reply: int = 0x00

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
            for pattern in ("HS*", "ECO????", "DCH????")
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("0001"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "0003"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "0002"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        for cmd in (b"\x11", b"\xf5"):
            await self._await_msg(BMS._cmd(cmd))
        return {
            "model": b2str(self._msg[0x11][3:-2]),
            "hw_version": b2str(self._msg[0xF5][3:-2]),
        }

    @override
    async def _fetch_limits(self) -> BMSLimits:
        """Fetch the thresholds (0x58 configuration frame)."""
        await self._await_msg(BMS._cmd(b"\x58"))
        return BMS._decode_limits(BMS._LIMIT_FIELDS, self._msg[0x58][3:-2], byteorder="little")

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Initialize RX/TX characteristics and protocol state."""
        await super()._init_connection(char_notify)
        await self._await_msg(BMS._cmd(b"\x00"))  # init

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(BMS._HEAD) or ((length := len(data)) < BMS._MIN_LEN):
            self._log.debug("incorrect SOF")
            return

        if length != data[2] + BMS._MIN_LEN:
            self._log.debug("invalid frame length %d != %d", length, data[2])
            return

        if data[1] != self._valid_reply:
            self._log.debug("unexpected response (type 0x%X)", data[1])
            return

        if not self._check_integrity(
            data, lambda x: crc_sum(x, 2), slice(1, -2), slice(-2, None), "little"
        ):
            return

        self._msg[data[1]] = bytes(data)
        self._msg_event.set()

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: bytes) -> bytes:
        """Assemble a Humsienk BMS command."""
        frame: Final[bytes] = cmd[:1] + b"\x00"
        return BMS._HEAD + frame + crc_sum(frame).to_bytes(2, byteorder="little")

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

        self._valid_reply = data[1]  # expected reply type
        await super()._await_msg(data, char, await_notify=await_notify, max_size=max_size)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        self._msg.clear()
        for cmd in BMS._CMDS:
            await self._await_msg(BMS._cmd(cmd))

        result: BMSSample = BMS._decode_data(BMS._FIELDS, data=self._msg, byteorder="little")
        result["cell_voltages"] = BMS._decode_cells(
            self._msg[0x22], cells=24, start=3, byteorder="little"
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg[0x21],
            values=6,
            start=23,
            size=1,
            byteorder="little",
            types=(TSKind.CELL,) * 4 + (TSKind.MOSFET, TSKind.AMBIENT),
        )

        # Add problem for cell disconnect bitmap
        if any(self._msg[0x20][14:17]):
            result["problem"] = True

        return result
