"""Module to support TDT BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from functools import lru_cache
from typing import ClassVar, Final, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.exc import BleakCharacteristicNotFoundError
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, TSKind
from aiobmsble._validation import raise_if
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError, BMSTimeoutError
from aiobmsble.plugin import (
    UINT8_MAX,
    BMSDp,
    BMSValue,
    CellDp,
    MatcherPattern,
    TempDp,
    b2str,
    crc_modbus,
)


class BMS(BaseBMS):
    """TDT BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "TDT", "model": "smart BMS"}
    _UUID_CFG: Final[str] = "fffa"
    _RSP_HEAD: Final[int] = 0x7E
    _CMD_HEADS: Final[set[int]] = {0x7E, 0x1E}  # alternative command head
    _TAIL: Final[int] = 0x0D
    _CMD_VER: Final[int] = 0x00
    _RSP_VER: Final[frozenset[int]] = frozenset({0x00, 0x01, 0x04})
    _CELL_POS: Final[int] = 0x8
    _INFO_LEN: Final[int] = 11  # minimal frame length, no data
    _MOSFETS_MSG: Final[int] = 0x8D
    _DEVICE_INFO_MSG: Final[int] = 0x92
    _FIELDS: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp("voltage", 2, 2, False, lambda x: x / 100, 0x8C),
        BMSDp(
            "current",
            0,
            2,
            False,
            lambda x: (x & 0x3FFF) / 10 * (-1 if x >> 15 else 1),
            0x8C,
        ),
        BMSDp("cycle_charge", 4, 2, False, lambda x: x / 10, 0x8C),
        BMSDp("battery_level", 12, 2, False, idx=0x8C),
        BMSDp("cycles", 8, 2, False, idx=0x8C),
        BMSDp("design_capacity", 10, 2, False, lambda x: x // 10, 0x8C),
        BMSDp("battery_health", 14, 2, False, idx=0x8C),
    )  # problem code, switches are not included in the list, but extra
    _FIELDS_v1: Final[tuple[BMSDp[BMSValue], ...]] = (
        BMSDp(
            "current",
            0,
            2,
            False,
            lambda x: (x & 0x3FFF) * (-1 if x >> 15 else 1),
            0x8C,
        ),
        BMSDp("cycle_charge", 4, 2, False, idx=0x8C),
        BMSDp("design_capacity", 10, 2, False, idx=0x8C),
    )

    _CMDS: Final = frozenset({field.idx for field in _FIELDS} | {_MOSFETS_MSG})

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._msg: dict[int, bytes] = {}
        self._cmd_heads: set[int] = BMS._CMD_HEADS
        self._valid_reply: int = 0  # expected reply type
        self._exp_len: int = 0
        self._fields: tuple[BMSDp[BMSValue], ...] = BMS._FIELDS
        self._crc_fix: bool | None = None  # disable CRC for 0x8D messages (BMS bug!)

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            *(
                MatcherPattern(
                    local_name=pattern,
                    service_uuid=normalize_uuid_str("fff0"),
                    connectable=True,
                )
                for pattern in ("WTDH*", "WT???AZ*")
            ),
            *(
                MatcherPattern(
                    local_name=pattern,
                    service_uuid=normalize_uuid_str("ffe1"),
                    connectable=True,
                )
                for pattern in ("HS*", "WT???BG*")
            ),
            MatcherPattern(manufacturer_id=54976, connectable=True),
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
    async def _fetch_device_info(self) -> BMSInfo:
        """Fetch the device information via BLE."""
        for head in self._cmd_heads:
            try:
                self._valid_reply = BMS._DEVICE_INFO_MSG
                await self._await_msg(BMS._cmd(BMS._DEVICE_INFO_MSG, cmd_head=head))
                break
            except TimeoutError:
                ...  # try next command head

        if BMS._DEVICE_INFO_MSG not in self._msg:
            # if BMS does not answer fallback to default
            return await super()._fetch_device_info()

        return {
            "sw_version": b2str(self._msg[BMS._DEVICE_INFO_MSG][8:28]),
            "manufacturer": b2str(self._msg[BMS._DEVICE_INFO_MSG][28:48]),
            "serial_number": b2str(self._msg[BMS._DEVICE_INFO_MSG][48:68]),
        }

    @staticmethod
    def _merge_fields(
        base: tuple[BMSDp[BMSValue], ...], overrides: tuple[BMSDp[BMSValue], ...]
    ) -> tuple[BMSDp[BMSValue], ...]:
        """Merge overrides into base fields, matching by name."""
        override_map: dict[str, BMSDp[BMSValue]] = {f.key: f for f in overrides}
        return tuple(override_map.get(f.key, f) for f in base)

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        try:
            await self._await_msg(data=b"HiLink", char=BMS._UUID_CFG, await_notify=False)
            if (ret := int.from_bytes(await self._client.read_gatt_char(BMS._UUID_CFG))) != 0x1:
                self._log.debug("error unlocking BMS: %X", ret)
        except BleakCharacteristicNotFoundError:
            self._log.debug("skipping unlock step")

        await super()._init_connection()
        _bms_info: BMSInfo = await self._fetch_device_info()
        if _bms_info.get("sw_version", "")[:-1].endswith("1."):
            self._fields = self._merge_fields(BMS._FIELDS, BMS._FIELDS_v1)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""

        if (
            len(data) >= BMS._INFO_LEN
            and data[0] == BMS._RSP_HEAD
            and (not self._frame or len(self._frame) >= self._exp_len)
        ):
            self._exp_len = min(BMS._INFO_LEN + int.from_bytes(data[6:8]), BMS._MAX_MSG_LEN)
            self._frame.clear()

        self._frame.extend(data)
        self._log.debug("RX BLE data (%s): %s", "start" if data == self._frame else "cnt.", data)

        # verify that data is long enough
        if len(self._frame) < max(BMS._INFO_LEN, self._exp_len):
            return

        if self._frame[-1] != BMS._TAIL:
            self._log.debug("frame end incorrect: %s", self._frame)
            self._frame.clear()
            return

        if self._frame[1] not in BMS._RSP_VER:
            self._log.debug("unknown frame version: V%.1f", self._frame[1] / 10)
            self._frame.clear()
            return

        if self._frame[4] or self._frame[5] != self._valid_reply:
            self._log.debug("unexpected BMS reply (error code: 0x%X)", self._frame[4])
            self._frame.clear()
            return

        if not self._check_integrity(
            self._frame, crc_modbus, slice(None, -3), slice(-3, -1), "big"
        ):
            if self._crc_fix is False or self._frame[5] != BMS._MOSFETS_MSG:
                self._frame.clear()
                return
            if self._crc_fix is None:
                # only 0x8D messages have wrong CRC, which seems to be 1 byte only
                self._crc_fix = int.from_bytes(self._frame[-3:-1]) <= UINT8_MAX
                if not self._crc_fix:
                    return
                self._log.warning("disabling CRC check, values might be unreliable")

        self._msg[self._frame[5]] = bytes(self._frame)[:-3]
        self._msg_event.set()

    @staticmethod
    @lru_cache(maxsize=32)
    def _cmd(cmd: int, data: bytes = b"", cmd_head: int = _RSP_HEAD) -> bytes:
        """Assemble a TDT BMS (only read) command."""
        raise_if(
            cmd in (0x8C, BMS._MOSFETS_MSG, BMS._DEVICE_INFO_MSG),
            ValueError,
            f"unsupported command: {cmd}",
        )

        frame = bytearray([cmd_head, BMS._CMD_VER, 0x1, 0x3, 0x0, cmd])
        frame.extend(len(data).to_bytes(2, "big", signed=False) + data)
        frame.extend(crc_modbus(frame).to_bytes(2, "big") + bytes([BMS._TAIL]))

        return bytes(frame)

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""

        for head in self._cmd_heads:
            try:
                for cmd in BMS._CMDS:
                    self._valid_reply = cmd
                    await self._await_msg(BMS._cmd(cmd, cmd_head=head))
                if len(self._cmd_heads) > 1:
                    self._log.debug("detected command head: 0x%X", head)
                    self._cmd_heads = {head}  # set to single head for further commands
                break
            except TimeoutError:
                ...  # try next command head
        else:
            raise BMSTimeoutError

        result: BMSSample = {
            "cell_count": int.from_bytes(
                self._msg[0x8C][BMS._CELL_POS : BMS._CELL_POS + 1] or b"\x00"
            )
        }
        temp_pos: Final[int] = BMS._CELL_POS + result["cell_count"] * 2 + 1
        if len(self._msg[0x8C]) <= temp_pos:
            raise BMSDataError
        result["temp_count"] = self._msg[0x8C][temp_pos]

        result["cell_voltages"] = BMS._decode_cells(
            self._msg[0x8C], CellDp(values=result.get("cell_count", 0), start=BMS._CELL_POS + 1)
        )
        result["temperatures"] = BMS._decode_temp(
            self._msg[0x8C],
            TempDp(
                start=BMS._CELL_POS + result.get("cell_count", 0) * 2 + 2,
                values=result["temp_count"],
                signed=False,
                offset=2730,
                divider=10,
                types=(TSKind.AMBIENT, TSKind.MOSFET) + (TSKind.CELL,) * 4,
            ),
        )
        idx: Final[int] = result.get("cell_count", 0) + result.get("temp_count", 0)
        if len(self._msg[BMS._MOSFETS_MSG]) <= BMS._CELL_POS + idx + 8:
            raise BMSDataError

        result |= BMS._decode_data(self._fields, self._msg, start=BMS._CELL_POS + idx * 2 + 2)
        result["problem_code"] = int.from_bytes(
            self._msg[BMS._MOSFETS_MSG][BMS._CELL_POS + idx + 6 : BMS._CELL_POS + idx + 8]
        )
        mosfets: Final[int] = self._msg[BMS._MOSFETS_MSG][BMS._CELL_POS + idx + 8]
        result |= {
            "charge_mosfet": bool(mosfets & 0x2),
            "discharge_mosfet": bool(mosfets & 0x4),
        }

        self._msg.clear()

        return result
