"""Module to support Saftkiste BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from datetime import UTC, datetime
from functools import cache
from string import ascii_uppercase, digits
from typing import ClassVar, Final, override
from zlib import crc32

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, TSKind
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSAuthError, BMSConfigError, BMSDataError
from aiobmsble.plugin import BMSDp, BMSValue, CellDp, MatcherPattern, TempDp


class BMS(BaseBMS):
    """Saftkiste BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Batterieschmiede", "model": "Saftkiste BMS"}
    _HEAD: Final[bytes] = b"\xf0\xff"
    _MAX_CELLS: Final[int] = 4
    _MIN_LEN: Final[int] = 5  # minimum length (SOF+type+16bit)
    _SECRET_LEN: Final[int] = 6  # secret is 6 uppercase letters or digits
    _VALID_RSP: Final[frozenset[int]] = frozenset({0x0, 0x2, 0x3, 0x10, 0x43})
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("cycle_charge", 7, 4, False, lambda x: x / 1000, 0x2),
        BMSDp("design_capacity", 11, 2, False, lambda x: x, 0x2),
        BMSDp("voltage", 13, 2, False, lambda x: x / 1000, 0x2),
        BMSDp("current", 15, 2, True, lambda x: x / 100, 0x2),
        BMSDp("cycles", 25, 2, False, idx=0x2),
        BMSDp("heater", 31, 1, False, bool, idx=0x2),
        BMSDp("balancer", 33, 1, False, bool, idx=0x2),
        BMSDp("problem_code", 38, 2, False, idx=0x2),
    )
    ACCEPT_SECRET: ClassVar[bool] = True

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: dict[int, bytes] = {}

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "manufacturer_id": 4660,
                "manufacturer_data_start": list(range(1, 8)),
                "connectable": True,
            },
        )

    @staticmethod
    @override
    def _uuid_services() -> tuple[str, ...]:
        """Return the UUIDs of the services required by the BMS."""
        return (normalize_uuid_str("6e400001-b5a3-f393-e0a9-e50e24dcca9e"),)

    @staticmethod
    @override
    def _uuid_rx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic providing notifications."""
        return "6e400003-b5a3-f393-e0a9-e50e24dcca9e"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "6e400002-b5a3-f393-e0a9-e50e24dcca9e"

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        await self._await_msg(BMS._cmd(0x2))
        hw, sw = self._msg[0x2][36], self._msg[0x2][37]
        return {
            "hw_version": f"{hw // 10}.{hw % 10}",
            "sw_version": f"{sw // 10}.{sw % 10}",
        }

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        await super()._init_connection(char_notify)
        if self._cfg.secret:
            self._log.debug("sending password")
            auth_cmd: bytes = (
                BMS._cmd(0x10)
                + self._cfg.secret[:6].encode("ASCII")
                + int(datetime.now(UTC).timestamp()).to_bytes(4, "little")
            )
            await self._await_msg(auth_cmd + (crc32(auth_cmd) & 0xFF).to_bytes(1))

            if 0x0 not in self._msg:
                msg = "Incorrect secret."
                raise BMSAuthError(msg)
        else:
            self._log.warning("no password provided")
        await self._await_msg(BMS._cmd(0x43) + b"\x01\x01\xe7\x80\x69\x96")

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)

        if (
            not data.startswith(BMS._HEAD)
            or len(data) < BMS._MIN_LEN
            or data[2] not in BMS._VALID_RSP
        ):
            self._log.debug("incorrect SOF")
            return

        if not self._check_integrity(
            data, lambda x: crc32(x) & 0xFF, slice(None, -1), slice(-1, None)
        ):
            return

        self._msg[data[2]] = bytes(data)
        self._msg_event.set()

    @staticmethod
    @cache
    def _cmd(cmd: int) -> bytes:
        """Assemble a Saftkiste BMS command."""
        raise_if(cmd in (0x2, 0x3, 0x4, 0x5, 0x10, 0x43), ValueError, f"unsupported command: {cmd}")
        return BMS._HEAD + cmd.to_bytes(1)

    @override
    def _check_secret(self) -> None:
        """Validate the secret format (6 uppercase letters or digits) before connecting."""
        super()._check_secret()
        if self._cfg.secret and (
            len(self._cfg.secret) != BMS._SECRET_LEN
            or any(c not in (ascii_uppercase + digits) for c in self._cfg.secret)
        ):
            self._log.error("Secret needs to be 6 characters, uppercase letters and digits only!")
            msg = "Invalid secret format."
            raise BMSConfigError(
                msg,
                bms_type=self.bms_type(),
                address=self._ble_device.address,
            )

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        for cmd in (0x2, 0x3):
            await self._await_msg(BMS._cmd(cmd))
        if not {0x2, 0x3}.issubset(self._msg.keys()):
            raise BMSDataError

        result: BMSSample = self._decode_data(BMS._FIELDS, self._msg, byteorder="little")
        result["cell_voltages"] = BMS._decode_cells(
            self._msg[0x2], CellDp(values=BMS._MAX_CELLS, start=17, byteorder="little")
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg[0x2],
            TempDp(
                start=27,
                values=2,
                byteorder="little",
                divider=100,
                types=(TSKind.CELL, TSKind.PCB),
            ),
        )

        return result
