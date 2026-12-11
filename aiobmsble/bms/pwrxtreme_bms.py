"""Module to support PowerXtreme BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from contextlib import suppress
from dataclasses import replace
import logging
from typing import ClassVar, Literal, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample
from aiobmsble.bms.topband_bms import BMS as TopbandBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern


class BMS(TopbandBMS):
    """PowerXtreme BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "PowerXtreme", "model": "smart BMS"}
    _FIELDS: tuple[BMSDp[BMSValue], ...] = tuple(
        replace(f, fct=lambda x: x / 10) if f.key == "current" else f
        for f in TopbandBMS._FIELDS  # noqa: SLF001 - patch parent field map
    )

    _ALIVE_INTERVAL = 3.0  # seconds
    _ctrl_proto: bytes = b""  # parse control protocol

    @override
    def __init__(
        self,
        ble_device: BLEDevice,
        config: BMSConfig | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize private BMS members."""
        super().__init__(ble_device, config, logger)
        self._alive_task: asyncio.Task[None] | None = None

    @staticmethod
    @override
    def device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "service_uuid": BMS.uuid_services()[0],
                "connectable": True,
                "manufacturer_id": 76,
            },
        )

    @staticmethod
    @override
    def uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("fff0"),)

    @staticmethod
    @override
    def uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "fff1"

    @staticmethod
    @override
    def uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "fff2"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        info_cmd: tuple[tuple[bytes, Literal["serial_number", "model"]], ...] = (
            (b"<M:SR>", "serial_number"),
            (b"<N:NA>", "model"),
        )
        bms_info: BMSInfo = await super()._fetch_device_info()

        for cmd, info in info_cmd:
            try:
                self._ctrl_proto = cmd[1:2]
                await self._await_msg(cmd)
                bms_info[info] = self._msg[2:].decode("ascii", errors="strict")
            except TimeoutError:
                self._log.debug("failed to fetch %s", info)
            except UnicodeError:
                self._log.debug("failed to decode %s", info)
            finally:
                self._ctrl_proto = b""
                self._msg_event.clear()

        return bms_info

    @override
    async def _alive(self) -> None:
        """Continuously poll the module so it keeps streaming."""
        with suppress(TimeoutError):
            self._ctrl_proto = b"I"
            await self._await_msg(b"<I:WA>")
            self._ctrl_proto = b""
            self._msg_event.clear()

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        if self._ctrl_proto:
            if (
                len(data) >= 3
                and data[0] == 0x3C
                and data[-1] == 0x3E
                and data[1] == self._ctrl_proto[0]
            ):
                self._log.debug("RX BLE data (ctrl): %s", data)
                self._msg = bytes(data[1:-1])
                self._msg_event.set()
                return
            self._log.debug("ignoring non-control data: %s", data)
            return
        super()._notification_handler(sender, data)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        await self._await_msg(b"<B:ST>", await_notify=False)
        await self._await_msg(b"<H:ST>", await_notify=False)

        await asyncio.wait_for(self._wait_event(), timeout=BMS._TIMEOUT)

        return self._decode_data(BMS._FIELDS, self._msg, byteorder="little") | {
            "cell_voltages": BMS._decode_cells(
                self._msg, cells=BMS._MAX_CELLS, start=22, byteorder="little"
            )
        }
