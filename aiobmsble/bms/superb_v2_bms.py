"""Module to support Super-B v2 BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice

from aiobmsble import BMSConfig, BMSInfo, BMSSample
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern


class BMS(BaseBMS):
    """Super-B v2 BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Super-B", "model": "Epsilon v2"}
    _NOTIFY_CHAR: Final[str] = "e0fef452-9d2b-4005-a1e3-69fe1102b436"
    _FRAME_LEN: Final[int] = 24
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("current", 6, 4, True, lambda x: x / 1000, 0x2),
        BMSDp("voltage", 10, 2, False, lambda x: x / 1000, 0x2),
        BMSDp("battery_level", 1, 1, False, idx=0x0),
        BMSDp("battery_health", 19, 1, False, idx=0x0),
        BMSDp("runtime", 20, 4, False, idx=0x0),
        BMSDp("cycles", 18, 1, False, idx=0x0),
        # BMSDp("problem", ?, 1, False, lambda x: not (x & 1), 0x0),
        # BMSDp("balancer", ?, 1, False, lambda x: bool(x & 0x80), 0x0),
    )
    _CMDS: Final[set[int]] = {field.idx for field in _FIELDS}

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

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            MatcherPattern(
                local_name="Epsilon*",
                manufacturer_id=0x50BE,
                manufacturer_data_start=list(b"Epsilon V2"),
                connectable=True,
            ),
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return ("cf9ccdf7-eee9-43ce-87a5-82b54af5324e",)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "cf9ccdfa-eee9-43ce-87a5-82b54af5324e"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "cf9ccdfa-eee9-43ce-87a5-82b54af5324e"

    @staticmethod
    @override
    def _raw_values() -> frozenset[BMSValue]:
        return frozenset({"runtime"})  # never calculate runtime

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        await super()._init_connection(char_notify)
        # subscribe to second notify characteristic
        await self._client.start_notify(BMS._NOTIFY_CHAR, self._notification_handler)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data from %s: %s", str(sender)[:8], data)

        if len(data) != BMS._FRAME_LEN:
            self._log.debug("incorrect frame length")
            return

        self._msg[data[0]] = bytes(data)
        if BMS._CMDS.issubset(self._msg.keys()):
            self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(b"\x21\x54\x00")
        result: BMSSample = self._decode_data(BMS._FIELDS, self._msg)

        # remove runtime if not discharging
        if result.get("runtime", 0) == 0xFFFFFFFF:
            result.pop("runtime", None)
        self._msg.clear()
        return result
