"""Module to support Redodo BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import contextlib
import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern, crc_sum


class BMS(BaseBMS):
    """Redodo BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Redodo", "model": "Bluetooth battery"}
    _HEAD_LEN: Final[int] = 3
    _MAX_CELLS: Final[int] = 16
    _MAX_TEMP: Final[int] = 5
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 12, 2, False, lambda x: x / 1000),
        BMSDp("current", 48, 4, True, lambda x: x / 1000),
        BMSDp("battery_level", 90, 2, False),
        BMSDp("battery_health", 92, 4, False),
        BMSDp("cycle_charge", 62, 2, False, lambda x: x / 100),
        BMSDp("design_capacity", 64, 4, False, lambda x: x // 100),
        BMSDp("cycles", 96, 4, False),
        BMSDp("balancing_cells", 84, 4, False, int),
        BMSDp("heater", 68, 4, False, bool),
        BMSDp("problem_code", 76, 8, False),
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
        self._temp_count: int = 1  # default to 1 temp sensor
        self._msg: bytes = b""

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            {  # patterns required to exclude "BT-ROCC2440"
                "local_name": pattern,
                "service_uuid": BMS._uuid_services()[0],
                "manufacturer_id": 0x585A,
                "connectable": True,
            }
            for pattern in (
                "P-12*",
                "P-24*",
                "PQ-12*",
                "PQ-24*",
                "R-12*",
                "R-24*",
                "RO-12*",
                "RO-24*",
                "T-12*",  # ECO-WORTHY
                "T-24*",  # ECO-WORTHY
                "L-12*",  # vv *** LiTime *** vv
                "L-24*",
                "L-51*",
                "LT-12???BG-A0[7-9]*",  # LiTime based on serial #
                "LT-24???B-A00[3-9]*",
                "LT-24???B-A0[1-9]*",
                "LT-24???B-A[1-9]*",
                "LT-51*",
                "S-*",  # Starry Sea by Litime
                "SS-*",  # Starry Sea
            )
        )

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
        return "ffe2"

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if len(data) < 3 or not data.startswith(b"\x00\x00"):
            self._log.debug("incorrect SOF")
            return

        if len(data) != data[2] + BMS._HEAD_LEN + 1:  # add header length and CRC
            self._log.debug("incorrect frame length (%i)", len(data))
            return

        if not self._check_integrity(
            data,
            crc_sum,
            slice(None, -1),
            slice(-1, None),
        ):
            return

        self._msg = bytes(data)
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(b"\x00\x00\x04\x01\x13\x55\xaa\x17")

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, byteorder="little")
        result["cell_voltages"] = BMS._decode_cells(
            self._msg, cells=BMS._MAX_CELLS, start=16, byteorder="little"
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg, values=BMS._MAX_TEMP, start=52, byteorder="little"
        )
        # Increase the sensor count when higher-index sensors report nonzero values
        with contextlib.suppress(StopIteration):
            self._temp_count = max(
                self._temp_count,
                next(
                    i
                    for i in range(min(BMS._MAX_TEMP, len(result["temperatures"])), 1, -1)
                    if result["temperatures"][i - 1] != 0.0
                ),
            )
        result["temperatures"] = result["temperatures"][: self._temp_count]
        result["temp_count"] = self._temp_count

        return result
