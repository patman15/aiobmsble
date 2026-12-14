"""Module to support Pylontech RT-series BMS (RT12100, RT12200, RT24100, ...).

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import logging
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSLimits, BMSSample, Limit
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSValue, LimitDp, MatcherPattern, b2str, crc_modbus


class BMS(BaseBMS):
    """Pylontech RT series BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Pylontech", "model": "RT series"}
    _DEV_ID: Final[int] = 1
    _REG_SN: Final[tuple[int, int]] = (0x2000, 8)
    # Contiguous block 0x1016-0x1022 = 13 registers
    _INFO_BLOCK: Final[tuple[int, int]] = (0x1016, 13)
    # Contiguous block 0x1023-0x1024 = 2 registers (charge voltage / discharge cutoff)
    _LIMIT_BLOCK: Final[tuple[int, int]] = (0x1023, 2)

    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 0, 2, False, lambda x: x / 100),
        BMSDp("current", 2, 2, True, lambda x: x / 10),
        BMSDp("battery_level", 12, 2, False),
        BMSDp("battery_health", 14, 2, False),
        BMSDp("power", 16, 2, False, float),
        BMSDp("design_capacity", 24, 2, False, lambda x: x // 10),
    )
    # Response data starts at byte 3 (after slave id, function code, byte count)
    _LIMIT_FIELDS: Final[tuple[LimitDp, ...]] = (
        LimitDp(Limit.PACK_OVP, "trip", 3, scale=0.01),  # charge voltage limit
        LimitDp(Limit.PACK_UVP, "trip", 5, scale=0.01),  # discharge cutoff voltage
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
        self._exp_len: int = 0

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "local_name": "RT[1-4][2,4,6,8]*",
                "service_uuid": normalize_uuid_str("180f"),
                "connectable": True,
            },
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return ("00010203-0405-0607-0809-0a0b0c0d1910",)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "00010203-0405-0607-0809-0a0b0c0d2b10"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "00010203-0405-0607-0809-0a0b0c0d2b11"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Read standard BT device info plus serial number from Modbus registers."""
        info: BMSInfo = await super()._fetch_device_info()

        try:
            await self._await_msg(
                BMS._cmd_modbus(dev_id=BMS._DEV_ID, addr=BMS._REG_SN[0], count=BMS._REG_SN[1])
            )
            if sn := b2str(self._msg[3 : 3 + BMS._REG_SN[1] * 2]):
                info["serial_number"] = sn
        except TimeoutError:
            pass

        return info

    @override
    async def _fetch_limits(self) -> BMSLimits:
        """Read charge voltage limit and discharge cutoff voltage registers."""
        await self._await_msg(
            BMS._cmd_modbus(dev_id=BMS._DEV_ID, addr=BMS._LIMIT_BLOCK[0], count=BMS._LIMIT_BLOCK[1])
        )
        return BMS._decode_limits(BMS._LIMIT_FIELDS, self._msg, byteorder="big")

    @override
    def _notification_handler(
        self,
        sender: BleakGATTCharacteristic,
        data: bytearray,
    ) -> None:
        """Accumulate BLE fragments; signal when a complete and valid Modbus frame arrives."""
        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        if len(self._frame) >= 5 and self._frame.startswith(b"\x01\x03"):
            self._exp_len = 3 + self._frame[2] + 2
        else:
            self._log.debug("unexpected SOF")
            self._frame.clear()
            return

        if not self._exp_len or len(self._frame) < self._exp_len:
            return

        frame = bytes(self._frame[: self._exp_len])
        self._frame.clear()
        self._exp_len = 0

        if not self._check_integrity(frame, crc_modbus, slice(None, -2), slice(-2, None), "little"):
            return

        self._msg = frame
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Read current BMS state and return a BMSSample."""
        await self._await_msg(
            BMS._cmd_modbus(dev_id=BMS._DEV_ID, addr=BMS._INFO_BLOCK[0], count=BMS._INFO_BLOCK[1])
        )

        result: BMSSample = BMS._decode_data(BMS._FIELDS, self._msg, start=3)
        # Modbus exposes only min/max cell aggregates (0x1018, 0x1019), not per-cell values.
        result["cell_voltages"] = BMS._decode_cells(self._msg, cells=2, start=7)
        result["temperatures"] = BMS._decode_temp(self._msg, values=2, start=11, divider=10)

        return result
