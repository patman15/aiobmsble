"""Module to support Saihang BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern, crc_modbus


class BMS(BaseBMS):
    """Saihang BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Saihang Technology", "model": "intelligent BMS"}
    _HEAD: Final[bytes] = b"\xa5\xa5"  # beginning of frame
    _MIN_FRAME_LEN: Final[int] = 7  # min frame length, including SOF and CRC
    _MAX_TEMP: Final[int] = 10
    _MAX_CELLS: Final[int] = 20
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
    def __init__(
        self,
        ble_device: BLEDevice,
        *,
        config: BMSConfig | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize private BMS members."""
        super().__init__(ble_device, config=config, logger=logger)
        self._msg: bytes = b""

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
            for pattern in ("HL*", "SH*")
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("fffa"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "fffc"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "fffb"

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
            self._msg, cells=result.get("cell_count", 0), start=45
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg,
            values=result.get("temp_count", 0),
            start=87,
            offset=2730,
            divider=10,
            types=(TSKind.CELL,) * result.get("temp_count", 0),
        ) + BMS._decode_temp(
            self._msg,
            values=2,
            start=107,
            offset=2730,
            divider=10,
            types=(TSKind.MOSFET, TSKind.AMBIENT),
        )
        result["temp_count"] = len(result["temperatures"])

        return result
