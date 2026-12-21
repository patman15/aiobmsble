"""Module to support SOK SK BMS over Modbus BLE.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, CellDp, MatcherPattern, TempDp, b2str, crc_modbus


class BMS(BaseBMS):
    """SOK SK BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "SOK", "model": "Modbus BMS"}
    _HEAD: Final[bytes] = b"\x01\x03\xf4"
    _FRAME_LEN: Final[int] = 249
    _MODEL_START: Final[int] = 187
    _MODEL_END: Final[int] = 207
    _CHARGE_MOS_BIT: Final[int] = 0x02
    _DISCHARGE_MOS_BIT: Final[int] = 0x04
    _HEATER_ON: Final[int] = 0x0010
    _BALANCER_ON: Final[int] = 0x0100
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 2, 2, False, lambda x: x / 100),
        BMSDp("battery_level", 4, 2, False),
        BMSDp("cycle_charge", 8, 2, False, lambda x: x / 100),
        BMSDp("design_capacity", 10, 2, False, lambda x: x // 100),
        BMSDp("battery_health", 6, 2, False),
        BMSDp("cycles", 14, 2, False),
        BMSDp("charge_mosfet", 24, 2, False, lambda x: bool(x & BMS._CHARGE_MOS_BIT)),
        BMSDp("discharge_mosfet", 24, 2, False, lambda x: bool(x & BMS._DISCHARGE_MOS_BIT)),
        BMSDp("current", 0, 2, True, lambda x: x / 100),
        BMSDp("heater", 30, 2, False, lambda x: bool(x == BMS._HEATER_ON)),
        BMSDp("balancer", 30, 2, False, lambda x: bool(x == BMS._BALANCER_ON)),
        BMSDp("cell_count", 34, 2, False),
        BMSDp("temp_count", 40, 2, False),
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
            {"local_name": f"SK{voltage}V*", "connectable": True} for voltage in ("12", "24", "36")
        )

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
        """Fetch model and serial number from the status registers."""
        info: BMSInfo = await super()._fetch_device_info()
        self._frame.clear()
        self._msg = b""
        await self._await_msg(BMS._cmd_modbus(dev_id=1, addr=0x80, count=0x7A))

        info.update(
            {
                "model": b2str(self._msg[BMS._MODEL_START : BMS._MODEL_END]),
                "serial_number": b2str(self._msg[BMS._MODEL_END : -2]),
            }
        )
        return info

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Assemble and validate a fragmented Modbus response."""
        self._log.debug("RX BLE data: %s", data)

        if not self._frame and not data.startswith(BMS._HEAD):
            self._log.debug("incorrect response header")
            return

        self._frame.extend(data)
        if len(self._frame) < BMS._FRAME_LEN:
            return

        if len(self._frame) != BMS._FRAME_LEN:
            self._log.debug("incorrect response length")
            self._frame.clear()
            return

        if not self._check_integrity(
            self._frame, crc_modbus, slice(None, -2), slice(-2, None), "little"
        ):
            self._frame.clear()
            return

        self._msg = bytes(self._frame)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        self._frame.clear()
        self._msg = b""
        await self._await_msg(BMS._cmd_modbus(dev_id=1, addr=0x80, count=0x7A))

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, start=3)
        result["cell_voltages"] = BMS._decode_cells(
            self._msg, CellDp(values=result.get("cell_count", 0), start=3 + 27 * 2)
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg,
            TempDp(
                start=3 + 59 * 2,
                values=result.get("temp_count", 0),
                divider=10,
                types=(TSKind.CELL, TSKind.CELL),
            ),
        ) + BMS._decode_temp(
            self._msg,
            TempDp(
                start=3 + 23 * 2,
                values=2,
                divider=10,
                types=(TSKind.MOSFET, TSKind.AMBIENT),
            ),
        )
        return result
