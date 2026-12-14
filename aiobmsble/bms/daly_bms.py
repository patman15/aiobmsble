"""Module to support Daly smart BMS.

Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
import logging
from typing import ClassVar, Final, NamedTuple, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSConfig, BMSInfo, BMSSample, TempSensor, TSKind
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSDataError, BMSTimeoutError
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern, b2str, crc_modbus


class _Proto(IntEnum):
    """Supported Daly protocol variants."""

    D2 = 0xD2
    X81 = 0x81


class BMS(BaseBMS):
    """Daly smart BMS class implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Daly", "model": "smart BMS"}
    _FCT_RD: Final[int] = 0x03
    _HEAD_LEN: Final[int] = 3
    _CRC_LEN: Final[int] = 2
    _MAX_TEMP: Final[int] = 8
    _MOSTEMP_POS: Final[int] = _HEAD_LEN + 8

    class _dcmd(NamedTuple):
        fct: int
        adr: int
        length: int

    @dataclass(frozen=True, slots=True)
    class _ProtoDef:
        """Definition of a Daly protocol variant."""

        resp: int
        max_cells: int
        cmds: tuple[BMS._dcmd, ...]
        info: BMS._dcmd
        mos: BMS._dcmd | None
        fields: tuple[BMSDp[BMSValue], ...]

    _PROTOS: Final[dict[_Proto, BMS._ProtoDef]] = {
        _Proto.D2: _ProtoDef(
            resp=0xD2,
            max_cells=32,
            cmds=(_dcmd(_FCT_RD, 0x0, 62),),
            info=_dcmd(_FCT_RD, 0xA9, 32),
            mos=_dcmd(_FCT_RD, 0x3E, 0x9),
            fields=(
                BMSDp("voltage", 80, 2, False, lambda x: x / 10, 62),
                BMSDp("current", 82, 2, False, lambda x: (x - 30000) / 10, 62),
                BMSDp("battery_level", 84, 2, False, lambda x: x / 10, 62),
                BMSDp("cycle_charge", 96, 2, False, lambda x: x / 10, 62),
                BMSDp("cell_count", 98, 2, False, lambda x: min(x, 32), 62),
                BMSDp("temp_count", 100, 2, False, lambda x: min(x, 8), 62),
                BMSDp("cycles", 102, 2, False, idx=62),
                BMSDp("delta_cell_voltage", 112, 2, False, lambda x: x / 1000, 62),
                BMSDp("problem_code", 116, 8, False, lambda x: x % 2**64, 62),
                BMSDp("balancing_cells", 104, 2, False, idx=62),
                BMSDp("charge_mosfet", 106, 2, False, bool, 62),
                BMSDp("discharge_mosfet", 108, 2, False, bool, 62),
            ),
        ),
        _Proto.X81: _ProtoDef(
            resp=0x51,
            max_cells=48,
            cmds=(_dcmd(_FCT_RD, 0x0, 64), _dcmd(_FCT_RD, 0x41, 62)),
            info=_dcmd(_FCT_RD, 0x178, 74),
            mos=None,
            fields=(
                BMSDp("voltage", 112, 2, False, lambda x: x / 10, 64),
                BMSDp("current", 114, 2, False, lambda x: (x - 30000) / 10, 64),
                BMSDp("battery_level", 116, 2, False, lambda x: x / 10, 64),
                BMSDp("cell_count", 120, 2, False, lambda x: min(x, 48), 64),
                BMSDp("cycle_charge", 20, 2, False, lambda x: x / 10, 62),
                BMSDp("temp_count", 122, 2, False, lambda x: min(x, 8), 64),
                BMSDp("cycles", 22, 2, False, idx=62),
                BMSDp("problem_code", 88, 4, False, idx=62),
                BMSDp("balancing_cells", 24, 2, False, idx=62),
                BMSDp("charge_mosfet", 34, 2, False, bool, 62),
                BMSDp("discharge_mosfet", 36, 2, False, bool, 62),
                BMSDp("heater", 40, 2, False, bool, 62),
            ),
        ),
    }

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
        self._proto: _Proto = _Proto.D2
        self._msg: bytes = b""
        self._fet_avail: bool | None = None

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            MatcherPattern(
                local_name="DL-*",
                service_uuid=BMS._uuid_services()[0],
                connectable=True,
            ),
            *(
                MatcherPattern(
                    manufacturer_id=m_id,
                    connectable=True,
                )
                for m_id in (0x102, 0x104, 0x107, 0x302, 0x303, 0x402)
            ),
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
        await self._await_msg(BMS._cmd_modbus(self._proto, *BMS._PROTOS[self._proto].info))
        if self._msg[0] == BMS._PROTOS[_Proto.X81].resp:
            return {
                "sw_version": b2str(self._msg[3:31]),
                "hw_version": b2str(self._msg[31:45]),
                "serial_number": b2str(self._msg[45:59]),
            }
        return {
            "sw_version": b2str(self._msg[3:19]),
            "hw_version": b2str(self._msg[19:35]),
            # "manuf.date": barr2str(self._msg[35:51]),
        }

    @override
    async def _init_connection(
        self, char_notify: BleakGATTCharacteristic | int | str | None = None
    ) -> None:
        await super()._init_connection(char_notify)
        for self._proto in BMS._PROTOS:
            try:
                await self._await_msg(
                    BMS._cmd_modbus(self._proto, *BMS._PROTOS[self._proto].cmds[0])
                )
                self._log.debug("detected protocol: 0x%X", self._proto)
                if BMS._PROTOS[self._proto].mos is None:
                    self._fet_avail = False
                break
            except TimeoutError:
                ...  # try next protocol
        else:
            self._proto = _Proto.D2  # fallback to first protocol
            raise BMSTimeoutError

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        self._log.debug("RX BLE data: %s", data)

        if (
            len(data) < BMS._HEAD_LEN
            or data[0] != BMS._PROTOS[self._proto].resp
            or data[1] != BMS._FCT_RD
            or data[2] != len(data) - BMS._HEAD_LEN - BMS._CRC_LEN
        ):
            self._log.debug("response data is invalid")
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
        result: BMSSample = {}
        proto_def = BMS._PROTOS[self._proto]
        if self._fet_avail in (True, None) and proto_def.mos is not None:
            try:
                # request MOS temperature (possible: response, stuck response, no response)
                await self._await_msg(BMS._cmd_modbus(self._proto, *proto_def.mos))

                if self._fet_avail is None and self._msg[
                    BMS._MOSTEMP_POS : BMS._MOSTEMP_POS + 2
                ] in (b"\x00\x00", b"\xff\xff"):
                    self._log.debug("MOS temperature invalid, deactivating")
                    self._fet_avail = False
                else:
                    result["temperatures"] = [
                        TempSensor(
                            int.from_bytes(
                                self._msg[BMS._MOSTEMP_POS : BMS._MOSTEMP_POS + 2],
                                byteorder="big",
                            )
                            - 40,
                            TSKind.MOSFET,
                        )
                    ]
                    self._fet_avail = True
            except TimeoutError:
                self._log.debug("MOS temperature read failed, deactivating")
                self._fet_avail = False

        rt_msgs: dict[int, bytes] = {}
        for cmd in proto_def.cmds:
            await self._await_msg(BMS._cmd_modbus(self._proto, *cmd))
            if self._msg[2] // 2 != cmd.length:
                self._log.debug("incorrect response %i", self._msg[2])
                break
            rt_msgs[cmd.length] = self._msg

        if len(rt_msgs) != len(proto_def.cmds):
            raise BMSDataError

        result |= BMS._decode_data(proto_def.fields, rt_msgs, start=BMS._HEAD_LEN)

        rt1_msg: Final[bytes] = next(iter(rt_msgs.values()))
        # add temperature sensors
        result.setdefault("temperatures", []).extend(
            BMS._decode_temp(
                rt1_msg,
                values=result.get("temp_count", 0),
                start=proto_def.max_cells * 2 + BMS._HEAD_LEN,
                offset=40,
            )
        )

        # get cell voltages
        result["cell_voltages"] = BMS._decode_cells(
            rt1_msg, cells=result.get("cell_count", 0), start=BMS._HEAD_LEN
        )

        return result
