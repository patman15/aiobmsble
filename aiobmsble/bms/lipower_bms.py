"""Module to support LiPower BMS.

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
from aiobmsble.exceptions import BMSTimeoutError
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern, crc_modbus


class BMS(BaseBMS):
    """LiPower BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Ective", "model": "LiPower BMS"}
    _DEV_IDS: Final[tuple[bytes, ...]] = (
        b"\x22",
        b"\x0b",
        b"\x08",
        b"\x38",
        b"\xba",
    )  # alternative device IDs
    _MIN_LEN: Final[int] = 5  # minimal frame length, including SOF and checksum
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 15, 2, False, lambda x: x / 10),
        BMSDp("current", 12, 3, False, lambda x: (x & 0xFFFF) * -(1 ** (x >> 16)) / 100),
        BMSDp("battery_level", 5, 2, False),
        BMSDp(
            "runtime",
            7,
            4,
            False,
            lambda x: (x >> 16) * BMS._HRS_TO_SECS + (x & 0xFFFF) * 60,
        ),
        BMSDp("cycle_charge", 3, 2, False),
        # BMSDp("power", 17, 2, False),  # disabled, due to precision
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
        self._heads: tuple[bytes, ...] = BMS._DEV_IDS
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return ({"service_uuid": normalize_uuid_str("af30"), "connectable": True},)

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
        return "ffe1"

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if (not data.startswith(self._heads)) or len(data) < BMS._MIN_LEN:
            self._log.debug("incorrect SOF")
            return

        if len(data) != data[2] + BMS._MIN_LEN:
            self._log.debug("incorrect frame length")
            return

        if not self._check_integrity(
            data,
            crc_modbus,
            slice(None, -2),
            slice(-2, None),
            "little",
        ):
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        for head in self._heads:
            try:
                await self._await_msg(
                    BMS._cmd_modbus(dev_id=int.from_bytes(head), addr=0x400, count=0x8)
                )
                if len(self._heads) > 1:
                    self._log.debug("detected frame head: %s", head.hex())
                    self._heads = (head,)  # set to single head for further commands
                break
            except TimeoutError:
                ...  # try next frame head
        else:
            raise BMSTimeoutError

        return BMS._decode_data(BMS._FIELDS, self._msg)
