"""Module to support Renogy BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic

from aiobmsble import BMSInfo, BMSLimits, BMSSample, Limit, PrbType as PT, Severity as Sv
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import (
    BUG_REPORTS_URL,
    BMSDp,
    BMSPrbDef,
    BMSValue,
    CellDp,
    GattDef,
    LimitDp,
    MatcherPattern,
    TempDp,
    b2str,
    crc_modbus,
)


class BMS(BaseBMS):
    """Renogy battery class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Renogy", "model": "Bluetooth battery"}
    GATT: ClassVar[GattDef] = GattDef(services=("ffd0", "fff0"), rx="fff1", tx="ffd1")
    _HEAD: Final[bytes] = b"\x30\x03"  # SOP, read fct (x03)
    _CRC_POS: Final[int] = -2
    _TEMP_POS: Final[int] = 37
    _CELL_POS: Final[int] = 3
    _MIN_LEN: Final[int] = 5
    _MIN_FRAME_LEN: Final[int] = 3  # minimum frame: SOF + byte count
    _PRB_MASK: Final[int] = ~((0xE << 16) | (0xFF << 8))
    # Limits block: registers 5200-5221 (22 registers, 44 bytes)
    _LIMIT_BLOCK: Final[tuple[int, int]] = (0x1402, 0x16)
    # Protection trips on the global limits block; positions are absolute frame bytes
    # (data starts at byte 3, register N at 3 + (N - 5200) * 2). High/low voltage and
    # temperature thresholds (5201/5202, 5205/5206, 5212/5213, 5216/5217) are only
    # warnings, the over2 current thresholds (5208, 5219) and the high current thresholds
    # (5210, 5221) share the single-trip Limit mapping or have no alarm bit, and are
    # therefore not exposed. Temperatures marked "signed" in the protocol carry a
    # symbol number and may be below 0 degC.
    _LIMIT_FIELDS: ClassVar[tuple[LimitDp, ...]] = (
        LimitDp(Limit.CELL_OVP, "trip", 3, scale=0.1),  # 5200
        LimitDp(Limit.CELL_UVP, "trip", 9, scale=0.1),  # 5203
        LimitDp(Limit.CHARGE_OTP, "trip", 11, scale=0.1),  # 5204
        LimitDp(Limit.CHARGE_UTP, "trip", 17, scale=0.1, signed=True),  # 5207
        LimitDp(Limit.CHARGE_OCP, "trip", 21, scale=0.01),  # 5209
        LimitDp(Limit.PACK_OVP, "trip", 25, scale=0.1),  # 5211
        LimitDp(Limit.PACK_UVP, "trip", 31, scale=0.1),  # 5214
        LimitDp(Limit.DISCHARGE_OTP, "trip", 33, scale=0.1),  # 5215
        LimitDp(Limit.DISCHARGE_UTP, "trip", 39, scale=0.1, signed=True),  # 5218
        LimitDp(Limit.DISCHARGE_OCP, "trip", 43, scale=0.01, signed=True),  # 5220
    )
    _FIELDS: ClassVar[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 5, 2, False, lambda x: x / 10),
        BMSDp("current", 3, 2, True, lambda x: x / 100),
        BMSDp("design_capacity", 11, 4, False, lambda x: x // 1000),
        BMSDp("cycle_charge", 7, 4, False, lambda x: x / 1000),
        BMSDp("cycles", 15, 2, False),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(1 << 16, PT.SHORT_CIRCUIT),
        BMSPrbDef(1 << 20, PT.CHARGE_OC, text="Charge overcurrent 2"),
        BMSPrbDef(1 << 21, PT.DISCHARGE_OC, text="Discharge overcurrent 2"),
        BMSPrbDef(1 << 22, PT.PACK_OV),
        BMSPrbDef(1 << 23, PT.CELL_UV),
        BMSPrbDef(1 << 24, PT.CELL_OV),
        BMSPrbDef(1 << 25, PT.CHARGE_OC, text="Charge overcurrent 1"),
        BMSPrbDef(1 << 26, PT.DISCHARGE_OC, text="Discharge overcurrent 1"),
        BMSPrbDef(1 << 27, PT.DISCHARGE_UT),
        BMSPrbDef(1 << 28, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 29, PT.CHARGE_UT),
        BMSPrbDef(1 << 30, PT.CHARGE_OT),
        BMSPrbDef(1 << 31, PT.PACK_UV),
        BMSPrbDef(1 << 0, PT.CELL_UV, Sv.WARN),
        BMSPrbDef(1 << 1, PT.CELL_OV, Sv.WARN),
        BMSPrbDef(1 << 2, PT.PACK_UV, Sv.WARN),
        BMSPrbDef(1 << 3, PT.PACK_OV, Sv.WARN),
        BMSPrbDef(1 << 4, PT.CHARGE_UT, Sv.WARN),
        BMSPrbDef(1 << 5, PT.CHARGE_OT, Sv.WARN),
        BMSPrbDef(1 << 6, PT.DISCHARGE_UT, Sv.WARN),
        BMSPrbDef(1 << 7, PT.DISCHARGE_OT, Sv.WARN),
    )

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._log.warning(
            "BMS Limits are not verified! Please raise an issue with a debug log at %s.",
            BUG_REPORTS_URL,
        )
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "local_name": "BT-TH-*",
                "service_uuid": BMS.GATT.services[0],
                "connectable": True,
            },
        )

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        await self._await_msg(self._cmd_modbus(dev_id=0x30, addr=0x13F0, count=0x1C))
        return {
            "serial_number": b2str(self._msg[15:31]),
            "name": b2str(self._msg[39:55]),
            "sw_version": b2str(self._msg[55:59]),
        }

    @override
    async def _fetch_limits(self) -> BMSLimits:
        """Read the protection thresholds (limit block registers 5200-5221)."""
        await self._await_msg(
            BMS._cmd_modbus(dev_id=0x30, addr=BMS._LIMIT_BLOCK[0], count=BMS._LIMIT_BLOCK[1])
        )
        return BMS._decode_limits(BMS._LIMIT_FIELDS, self._msg)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(BMS._HEAD) or len(data) < BMS._MIN_FRAME_LEN:
            self._log.debug("incorrect SOF")
            return

        if data[2] + BMS._MIN_LEN != len(data):
            self._log.debug("incorrect frame length: %i != %i", len(data), data[2] + BMS._MIN_LEN)
            return

        if not self._check_integrity(
            data,
            crc_modbus,
            slice(None, BMS._CRC_POS),
            slice(BMS._CRC_POS, None),
            "little",
        ):
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @staticmethod
    def _read_int16(data: bytes, pos: int, *, signed: bool = False) -> int:
        return int.from_bytes(data[pos : pos + 2], byteorder="big", signed=signed)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        await self._await_msg(self._cmd_modbus(dev_id=0x30, addr=0x13B2, count=0x7))
        result: BMSSample = BMS._decode_data(self._FIELDS, self._msg)

        await self._await_msg(self._cmd_modbus(dev_id=0x30, addr=0x1388, count=0x22))
        result["cell_count"] = BMS._read_int16(self._msg, BMS._CELL_POS)
        result["cell_voltages"] = BMS._decode_cells(
            self._msg,
            CellDp(
                values=min(16, result.get("cell_count", 0)),
                start=BMS._CELL_POS + 2,
                byteorder="big",
                divider=10,
            ),
        )

        result["temp_count"] = BMS._read_int16(self._msg, BMS._TEMP_POS)
        result["temperatures"] = BMS._decode_temp(
            self._msg,
            TempDp(
                start=BMS._TEMP_POS + 2,
                values=min(16, result.get("temp_count", 0)),
                divider=10,
            ),
        )

        await self._await_msg(self._cmd_modbus(dev_id=0x30, addr=0x13EC, count=0x8))
        if len(self._msg) < BMS._MIN_LEN + 0x8 * 2:
            raise BMSDataError
        result["problem_code"] = int.from_bytes(self._msg[3:19], byteorder="big") & BMS._PRB_MASK
        result["charge_mosfet"] = bool(self._msg[16] & 0x2)
        result["discharge_mosfet"] = bool(self._msg[16] & 0x4)
        result["heater"] = bool(self._msg[17] & 0x20)

        return result
