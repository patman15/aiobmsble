"""Module to support Rolls VB-series LFP BMS (RD-RJ8S150A).

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern, crc_modbus


class BMS(BaseBMS):
    """Rolls VB-series LFP battery class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Rolls", "model": "VB-series", "model_id": "RD-RJ8S150A"}
    _DEV_ID: Final[int] = 0xD2
    _HEAD_LEN: Final[int] = 3  # device id, function code, byte count
    _CRC_POS: Final[int] = -2
    _REG_COUNT: Final[int] = 0x10  # request size
    _MAX_CELLS: Final[int] = 16
    _MAX_TEMPS: Final[int] = 6
    _BLOCKS: Final[tuple[int, ...]] = (0x0000, 0x0020, 0x0030)  # used as message index in _FIELDS
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 0x08 * 2, 2, False, lambda x: x / 10, 0x20),
        BMSDp("current", 0x09 * 2, 2, False, lambda x: (30000 - x) / 10, 0x20),
        BMSDp("battery_level", 0x0A * 2, 2, False, lambda x: x / 10, 0x20),
        BMSDp("cycle_charge", 0x00 * 2, 2, False, lambda x: x / 10, 0x30),
        BMSDp("cycles", 0x03 * 2, 2, False, idx=0x30),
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
        return (
            {
                "local_name": "RD????????????",
                "service_data_uuid": normalize_uuid_str("ffe1"),
                "connectable": True,
            },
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
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if not data.startswith(bytes([BMS._DEV_ID, 0x03])) or len(data) < 3:
            self._log.debug("incorrect SOF")
            return

        if data[2] + 5 != len(data):
            self._log.debug("incorrect frame length: %i != %i", len(data), data[2] + 5)
            return

        if not self._check_integrity(
            data, crc_modbus, slice(None, BMS._CRC_POS), slice(BMS._CRC_POS, None), "little"
        ):
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        msgs: dict[int, bytes] = {}
        for addr in BMS._BLOCKS:
            await self._await_msg(
                self._cmd_modbus(dev_id=BMS._DEV_ID, addr=addr, count=BMS._REG_COUNT)
            )
            msgs[addr] = self._msg

        result: BMSSample = BMS._decode_data(BMS._FIELDS, msgs, start=BMS._HEAD_LEN)
        result["cell_voltages"] = BMS._decode_cells(
            msgs[0x00], cells=BMS._MAX_CELLS, start=BMS._HEAD_LEN
        )
        result["temperatures"] = BMS._decode_temp(
            msgs[0x20], values=BMS._MAX_TEMPS, start=BMS._HEAD_LEN, offset=40
        )

        return result
