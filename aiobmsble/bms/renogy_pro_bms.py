"""Module to support Renogy Pro BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo
from aiobmsble._validation import ensure
from aiobmsble.bms.renogy_bms import BMS as RENOGYBMS
from aiobmsble.exceptions import BMSUnsupportedError
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern


class BMS(RENOGYBMS):
    """Renogy Pro battery class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Renogy", "model": "BT battery pro"}
    _FIELDS: ClassVar[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 5, 2, False, lambda x: x / 10, 0x7),
        BMSDp("current", 3, 2, True, lambda x: x / 10, 0x7),
        BMSDp("design_capacity", 11, 4, False, lambda x: x // 1000, 0x7),
        BMSDp("cycle_charge", 7, 4, False, lambda x: x / 1000, 0x7),
        BMSDp("cycles", 15, 2, False, idx=0x7),
        # RNGC type seems to have cycles in wrong byte order
        # https://github.com/patman15/BMS_BLE-HA/issues/596
        BMSDp("problem_code", 3, 16, False, lambda x: x & BMS._PRB_MASK, 0x8),
        BMSDp("charge_mosfet", 16, 1, False, lambda x: bool(x & 0x2), 0x8),
        BMSDp("discharge_mosfet", 16, 1, False, lambda x: bool(x & 0x4), 0x8),
        BMSDp("heater", 17, 1, False, lambda x: bool(x & 0x20), 0x8),
    )

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._char_write_handle: int = -1
        self._msg: dict[int, bytes] = {}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return tuple(
            {
                "local_name": pattern,
                "manufacturer_id": 0xE14C,
                "connectable": True,
            }
            for pattern in ("RNGRBP*", "RNGC*", "RNGPRO*")
        )

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        """Initialize RX/TX characteristics and protocol state."""
        char_notify_handle: int = -1
        self._char_write_handle = -1
        ensure(char_notify is None, ValueError, f"char_notify not used for {self.__module__}")
        tx_uuid: Final[str | None] = BMS.GATT.tx and normalize_uuid_str(BMS.GATT.tx)

        for service in self._client.services:
            self._log.debug(
                "service %s (#%i): %s",
                service.uuid,
                service.handle,
                service.description,
            )
            for char in service.characteristics:
                self._log.debug(
                    "characteristic %s (#%i): %s",
                    char.uuid,
                    char.handle,
                    char.properties,
                )
                if (
                    service.uuid == BMS.GATT.services[0]
                    and char.uuid == tx_uuid
                    and any(prop in char.properties for prop in ("write", "write-without-response"))
                ):
                    self._char_write_handle = char.handle
                if (
                    service.uuid == BMS.GATT.services[1]
                    and char.uuid == normalize_uuid_str(BMS.GATT.rx)
                    and "notify" in char.properties
                ):
                    char_notify_handle = char.handle

        if char_notify_handle == -1 or self._char_write_handle == -1:
            self._log.debug("failed to detect characteristics")
            msg = f"Failed to detect characteristics from {self.name}."
            raise BMSUnsupportedError(msg)
        self._log.debug(
            "using characteristics handle #%i (notify), #%i (write).",
            char_notify_handle,
            self._char_write_handle,
        )

        await super()._init_connection(char_notify_handle)

    @override
    async def _await_msg(
        self,
        data: bytes,
        char: int | str | None = None,
        *,
        await_notify: bool = True,
        max_size: int = 0,
    ) -> None:
        """Send data to the BMS and wait for valid reply notification."""

        await super()._await_msg(
            data, self._char_write_handle, await_notify=await_notify, max_size=max_size
        )
