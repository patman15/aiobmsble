"""Module to support Saihang BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic

from aiobmsble import BMSInfo, BMSLimits, BMSSample, Limit, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError
from aiobmsble.plugin import (
    BMSDp,
    BMSValue,
    CellDp,
    GattDef,
    LimitDp,
    MatcherPattern,
    TempDp,
    crc_modbus,
)


class BMS(BaseBMS):
    """Saihang BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Saihang Technology", "model": "intelligent BMS"}
    GATT: ClassVar[GattDef] = GattDef(services=("fffa",), rx="fffc", tx="fffb")
    _HEAD: Final[bytes] = b"\xa5\xa5"  # beginning of frame
    _MIN_FRAME_LEN: Final[int] = 7  # min frame length, including SOF and CRC
    _MAX_TEMP: Final[int] = 10
    _MAX_CELLS: Final[int] = 20
    # overvoltage thresholds in the telemetry block, positions are frame offsets (incl. header)
    _LIMIT_FIELDS: Final[tuple[LimitDp, ...]] = (
        LimitDp(Limit.PACK_OVP, "trip", 129, size=4, scale=0.001),
        LimitDp(Limit.PACK_OVP, "release", 133, size=4, scale=0.001),
        LimitDp(Limit.PACK_OVP, "delay", 137, scale=0.1),  # divisor 10
        LimitDp(Limit.CELL_OVP, "trip", 141, scale=0.001),
        LimitDp(Limit.CELL_OVP, "release", 143, scale=0.001),
        LimitDp(Limit.CELL_OVP, "delay", 145, scale=0.1),  # divisor 10
    )
    _MIN_LIMIT_LEN: Final[int] = 147  # frame length covering the last threshold (145..146)
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("current", 5, 4, True, lambda x: x / 100),
        BMSDp("voltage", 9, 4, False, lambda x: x / 100),
        BMSDp("battery_level", 13, 2, False),
        BMSDp("battery_health", 15, 2, False),
        BMSDp("cycle_charge", 17, 4, False, lambda x: x / 100),
        BMSDp("design_capacity", 25, 4, False, lambda x: x // 100),
        BMSDp("cycles", 29, 2, False),
        BMSDp("problem_code", 31, 2, False, lambda x: ~x & 0xFFFF),
        BMSDp("charge_mosfet", 37, 2, False, lambda x: bool(x & 0x0200)),
        BMSDp("discharge_mosfet", 37, 2, False, lambda x: bool(x & 0x0400)),
        BMSDp("balancing_cells", 41, 2, False),
        BMSDp("cell_count", 43, 2, False, lambda x: min(x, BMS._MAX_CELLS)),
        BMSDp("temp_count", 85, 2, False, lambda x: min(x, BMS._MAX_TEMP)),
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
            {
                "local_name": pattern,
                "service_uuid": BMS.GATT.services[0],
                "connectable": True,
            }
            for pattern in ("HL*", "SH*")
        )

    @override
    async def _fetch_limits(self) -> BMSLimits:
        """Fetch the overvoltage protection thresholds from the telemetry register block."""
        await self._await_msg(BMS._HEAD + BMS._cmd_modbus(count=0x48))
        if len(self._msg) < BMS._MIN_LIMIT_LEN:
            raise BMSDataError
        return BMS._decode_limits(BMS._LIMIT_FIELDS, self._msg)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(BMS._HEAD):
            self._log.debug("incorrect SOF")
            return

        if len(data) < BMS._MIN_FRAME_LEN or len(data) != BMS._MIN_FRAME_LEN + data[4]:
            self._log.debug("incorrect frame length %d", len(data))
            return

        if not self._check_integrity(
            data,
            crc_modbus,
            slice(2, -2),
            slice(-2, None),
            "little",
        ):
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(BMS._HEAD + BMS._cmd_modbus(count=0x48))

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg)
        result["cell_voltages"] = BMS._decode_cells(
            self._msg, CellDp(values=result.get("cell_count", 0), start=45)
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg,
            TempDp(
                start=87,
                values=result.get("temp_count", 0),
                offset=2730,
                divider=10,
                types=(TSKind.CELL,) * result.get("temp_count", 0),
            ),
        ) + BMS._decode_temp(
            self._msg,
            TempDp(
                start=107,
                values=2,
                offset=2730,
                divider=10,
                types=(TSKind.MOSFET, TSKind.AMBIENT),
            ),
        )
        result["temp_count"] = len(result["temperatures"])

        return result
