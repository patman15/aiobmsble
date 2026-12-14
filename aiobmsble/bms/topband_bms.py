"""Module to support Topband BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample, PrbType as PT, TempSensor as TS
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSPrbDef, BMSValue, MatcherPattern, crc_sum


class BMS(BaseBMS):
    """Topband BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Topband", "model": "smart BMS"}
    _HEX_UPPER: Final[frozenset[int]] = frozenset(b"0123456789ABCDEF")
    _HEAD_TABLE = bytes(0x00 if chr(i) in "0123456789ABCDEF" else 0xFF for i in range(256))
    _HEAD_RSP: Final[bytes] = bytes(c for c in range(256) if chr(c) not in "0123456789ABCDEF")
    _MAX_CELLS: Final[int] = 16
    _INFO_LEN: Final[int] = 113
    _CRC_LEN: Final[int] = 4
    FIELDS: ClassVar[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 0, 4, False, lambda x: x / 1000),
        BMSDp("current", 4, 4, True, lambda x: x / 1000),
        BMSDp("battery_level", 14, 2, False),
        BMSDp("cycle_charge", 8, 4, False, lambda x: x / 1000),
        BMSDp("cycles", 12, 2, False),
        BMSDp("temperatures", 16, 2, False, lambda x: [TS(round(x / 10 - 273.15, 3))]),
        BMSDp("problem_code", 18, 1, False),
    )
    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(1 << 0, PT.CHARGE_OT),
        BMSPrbDef(1 << 1, PT.DISCHARGE_OT),
        BMSPrbDef(1 << 2, PT.CHARGE_UT),
        BMSPrbDef(1 << 3, PT.DISCHARGE_UT),
        BMSPrbDef(1 << 4, PT.DISCHARGE_OC),
        BMSPrbDef(1 << 5, PT.CHARGE_OC),
        BMSPrbDef(1 << 6, PT.PACK_UV),
        BMSPrbDef(1 << 7, PT.PACK_OV),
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
                "service_uuid": BMS._uuid_services()[0],
                "service_data_uuid": "",
                "connectable": True,
                "manufacturer_id": m_id,
            }
            for m_id in (0, 0xFFFF)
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
        return "ffe4"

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

        # check for beginning of frame
        if (start := bytes(data).translate(BMS._HEAD_TABLE).rfind(0xFF)) != -1 and (
            len(self._frame) + start <= BMS._INFO_LEN or not self._frame
        ):
            data = data[start:]
            self._frame.clear()

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if len(self._frame) < BMS._INFO_LEN:
            return

        del self._frame[BMS._INFO_LEN :]
        self._frame = self._frame.rstrip(BMS._HEAD_RSP)

        # Handle potential two headers in final chunk
        if len(self._frame[1:]) % 2 or not BMS._HEX_UPPER.issuperset(self._frame[1:]):
            self._log.debug("incorrect frame coding: %s", self._frame)
            self._frame.clear()
            return

        _dec: Final[bytes] = bytes.fromhex(self._frame[1:].decode())

        if not self._check_integrity(
            _dec, lambda x: crc_sum(x, 2), slice(None, -2), slice(-2, None)
        ):
            self._frame.clear()
            return

        self._msg = _dec
        self._msg_event.set()
        self._frame.clear()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        await asyncio.wait_for(self._wait_event(), timeout=BMS._TIMEOUT)
        return self._decode_data(BMS.FIELDS, self._msg, byteorder="little") | {
            "cell_voltages": BMS._decode_cells(
                self._msg, cells=BMS._MAX_CELLS, start=22, byteorder="little"
            )
        }
