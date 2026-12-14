"""Module to support Super-B BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
import logging
from struct import unpack_from
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice

from aiobmsble import BMSConfig, BMSInfo, BMSSample
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern


class BMS(BaseBMS):
    """Super-B BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Super-B", "model": "Epsilon"}
    _INFO_LEN: Final[int] = 20
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("battery_level", 2, 1, False),
        BMSDp("battery_health", 3, 1, False),
        BMSDp("runtime", 4, 4, False, int),
        BMSDp("problem_code", 1, 1, False, lambda x: (x & 0x1) ^ 0x1),
        BMSDp("balancer", 1, 1, False, lambda x: bool(x & 0x80)),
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
        return (MatcherPattern(local_name="Epsilon-*", connectable=True),)

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return ("74b9c2d1-dc6d-42cf-a2e9-7398b8fc2e70",)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "6edadbe4-4f53-4a5a-96ed-02f93db93790"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands.

        Raises:
            NotImplementedError: if the BMS is receive-only and has no write characteristic.
        """
        raise NotImplementedError

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if len(data) != BMS._INFO_LEN:
            self._log.debug("incorrect frame length")
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        await asyncio.wait_for(self._wait_event(), timeout=BMS._TIMEOUT)
        result: BMSSample = self._decode_data(BMS._FIELDS, self._msg)

        result["current"] = round(unpack_from(">f", self._msg, 8)[0], 3)
        result["voltage"] = round(unpack_from(">f", self._msg, 12)[0], 3)

        # remove runtime if not discharging
        if result.get("current", 0) >= 0:
            result.pop("runtime", None)

        return result
