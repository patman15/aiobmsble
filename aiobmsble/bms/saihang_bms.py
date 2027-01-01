"""Module to support Saihang BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic

from aiobmsble import BMSInfo, BMSLimits, BMSSample, Limit, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import (
    MB_READ,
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
    _MIN_LEN: Final[int] = 7  # min frame length, including SOF and CRC
    _MAX_TEMP: Final[int] = 10
    _MAX_CELLS: Final[int] = 20
    # threshold registers 0x3E..0x51 (frame offsets 129..168)
    _LIMIT_ADDR: Final[int] = 0x3E
    _LIMIT_CNT: Final[int] = 0x14
    # protection thresholds, positions include the five-byte header of the limits reply
    _LIMIT_FIELDS: Final[tuple[LimitDp, ...]] = (
        LimitDp(Limit.PACK_OVP, "trip", 5, size=4, scale=0.001),
        LimitDp(Limit.PACK_OVP, "release", 9, size=4, scale=0.001),
        LimitDp(Limit.PACK_OVP, "delay", 13, scale=0.1),
        LimitDp(Limit.CELL_OVP, "trip", 17, scale=0.001),
        LimitDp(Limit.CELL_OVP, "release", 19, scale=0.001),
        LimitDp(Limit.CELL_OVP, "delay", 21, scale=0.1),
        LimitDp(Limit.PACK_UVP, "trip", 27, size=4, scale=0.001),
        LimitDp(Limit.PACK_UVP, "release", 31, size=4, scale=0.001),
        LimitDp(Limit.PACK_UVP, "delay", 35, scale=0.1),
        LimitDp(Limit.CELL_UVP, "trip", 39, scale=0.001),
        LimitDp(Limit.CELL_UVP, "release", 41, scale=0.001),
        LimitDp(Limit.CELL_UVP, "delay", 43, scale=0.1),
    )
    # telemetry registers 0x00..0x3D (frame offsets 5..128)
    _RT_CNT: Final[int] = _LIMIT_ADDR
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
        self._msg: dict[int, bytes] = {}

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
        """Fetch the protection thresholds from the threshold register block."""
        await self._query_modbus(
            self._msg, regset=((BMS._LIMIT_ADDR, BMS._LIMIT_CNT),), header=BMS._HEAD
        )
        return BMS._decode_limits(BMS._LIMIT_FIELDS, self._msg[BMS._LIMIT_CNT])

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(BMS._HEAD):
            self._log.debug("incorrect SOF")
            return

        if len(data) < BMS._MIN_LEN or len(data) != BMS._MIN_LEN + data[4]:
            self._log.debug("incorrect frame length %d", len(data))
            return

        if data[3] != MB_READ:
            self._log.debug("unexpected Modbus function %02x", data[3])
            return

        if not self._check_integrity(
            data,
            crc_modbus,
            slice(2, -2),
            slice(-2, None),
            "little",
        ):
            return

        self._msg[data[4] // 2] = bytes(data)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._query_modbus(self._msg, regset=((0x0, BMS._RT_CNT),), header=BMS._HEAD)

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg[BMS._RT_CNT])
        result["cell_voltages"] = BMS._decode_cells(
            self._msg[BMS._RT_CNT], CellDp(values=result.get("cell_count", 0), start=45)
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg[BMS._RT_CNT],
            TempDp(
                start=87,
                values=result.get("temp_count", 0),
                offset=2730,
                divider=10,
                types=(TSKind.CELL,) * result.get("temp_count", 0),
            ),
        ) + BMS._decode_temp(
            self._msg[BMS._RT_CNT],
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
