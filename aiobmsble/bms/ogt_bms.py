"""Module to support Offgridtec Smart Pro BMS.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from string import digits, hexdigits
from typing import ClassVar, Final, NamedTuple, override

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.uuids import normalize_uuid_str

from aiobmsble import BMSInfo, BMSSample, TempSensor as TS
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSTimeoutError
from aiobmsble.plugin import BMSDp, BMSValue, MatcherPattern


class BMS(BaseBMS):
    """Offgridtec LiFePO4 Smart Pro type A and type B BMS implementation."""

    INFO: ClassVar[BMSInfo] = {"manufacturer": "Offgridtec", "model": "LiFePo4 Smart Pro"}
    _SKIP_INFO_CHARS = True  # device reports mock values
    # magic crypt sequence of length 16
    _CRY_SEQ: Final[tuple[int, ...]] = (2, 5, 4, 3, 1, 4, 1, 6, 8, 3, 7, 2, 5, 8, 9, 3)
    _FIELDS_A: Final[tuple[BMSDp[BMSValue], ...]] = (  # Fields for type A
        BMSDp("battery_level", 0, 1, False, idx=2),
        BMSDp("cycle_charge", 0, 3, False, lambda x: x / 1000, 4),
        BMSDp("voltage", 0, 2, False, lambda x: x / 1000, 8),
        BMSDp("temperatures", 0, 2, False, lambda x: [TS(round(x / 10 - 273.15, 3))], 12),
        BMSDp("current", 0, 3, False, lambda x: x / 100, 16),
        BMSDp("runtime", 0, 2, False, lambda x: x * 60, 24),
        BMSDp("cycles", 0, 2, False, idx=44),
        BMSDp("design_capacity", 0, 3, False, lambda x: x // 1000, 60),
    )
    _FIELDS_B: Final[tuple[BMSDp[BMSValue], ...]] = (  # Fields for type B
        BMSDp("temperatures", 0, 2, False, lambda x: [TS(round(x / 10 - 273.15, 3))], 8),
        BMSDp("voltage", 0, 2, False, lambda x: x / 1000, 9),
        BMSDp("current", 0, 3, False, lambda x: x / 1000, 10),
        BMSDp("battery_level", 0, 1, False, idx=13),
        BMSDp("cycle_charge", 0, 3, False, lambda x: x / 1000, 15),
        BMSDp("runtime", 0, 2, False, lambda x: x * 60, 18),
        BMSDp("cycles", 0, 2, False, idx=23),
        BMSDp("design_capacity", 0, 3, False, lambda x: x // 1000, 24),
    )

    _NAME_PREFIX_LEN: Final[int] = 10  # "SmartBat-" + type char; serial starts after it
    _MIN_RESP_LEN: Final[int] = 8  # minimum scrambled response length ("+RD," + reg + CRLF)
    _RESP_16BIT_LEN: Final[int] = 12  # 16-bit response length; longer responses carry a multiplier

    class _Response(NamedTuple):
        reg: int  # 0: Err, -1: decode error
        value: int

    @override
    def _init_state(self) -> None:
        """Initialize private BMS members."""
        self._type: str = (
            self.name[9]
            if len(self.name) > self._NAME_PREFIX_LEN and set(self.name[10:]).issubset(digits)
            else "?"
        )
        self._key: int = (
            sum(BMS._CRY_SEQ[int(c, 16)] for c in (f"{int(self.name[10:]):0>4X}"))
            if self._type in "AB"
            else 0
        ) + (5 if (self._type == "A") else 8)
        self._log.info(
            "%s type: %c, ID: %s, key: 0x%X",
            self.bms_descr(),
            self._type,
            self.name[10:],
            self._key,
        )
        self._exp_reply: int = 0x0
        self._response: BMS._Response = BMS._Response(0, 0)
        self._fields: tuple[BMSDp[BMSValue], ...] = (
            BMS._FIELDS_A if self._type == "A" else BMS._FIELDS_B if self._type == "B" else ()
        )
        self._header: str = "+RAA" if self._type == "A" else "+R16" if self._type == "B" else ""
        if not self._fields:
            self._log.exception("unknown device type '%c'", self._type)

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the Bluetooth advertisement patterns used to identify the BMS."""
        return (
            {
                "local_name": "SmartBat-[AB]*",
                "service_uuid": BMS._uuid_services()[0],
                "connectable": True,
            },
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
        return "fff4"

    @staticmethod
    @override
    def _uuid_tx() -> str:
        """Return the UUID (16/32/128-bit) of the characteristic used to send commands."""
        return "fff6"

    @override
    async def _fetch_device_info(self) -> BMSInfo:  # char "180a" contains garbage
        """Fetch the device information via BLE."""
        return {"serial_number": self.name[10:]}

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        self._log.debug("RX BLE data: %s", data)

        self._response = self._ogt_response(data)

        # check that descrambled message is valid
        if self._response.reg == -1:
            self._log.debug("response data is invalid")
            return

        if self._response.reg not in (0, self._exp_reply):
            self._log.debug("wrong register response")
            return

        self._exp_reply = -1
        self._msg_event.set()

    def _ogt_response(self, resp: bytearray) -> _Response:
        """Descramble a response from the BMS."""

        try:
            msg: Final[str] = bytes((resp[x] ^ self._key) for x in range(len(resp))).decode(
                encoding="ascii"
            )
        except UnicodeDecodeError:
            return BMS._Response(-1, 0)

        self._log.debug("response: %s", msg.rstrip("\r\n"))
        # verify correct response
        if len(msg) < self._MIN_RESP_LEN or not msg.startswith("+RD,"):
            return BMS._Response(-1, 0)
        if msg[4:7] == "Err":
            return BMS._Response(0, 0)
        if len(msg) % 2 or not msg.endswith("\r\n") or not all(c in hexdigits for c in msg[4:-2]):
            return BMS._Response(-1, 0)

        # 16-bit value in network order (plus optional multiplier for 24-bit values)
        # multiplier has 1 as minimum due to current value in A type battery
        signed: bool = len(msg) > self._RESP_16BIT_LEN
        value: int = int.from_bytes(bytes.fromhex(msg[6:10]), byteorder="little", signed=signed) * (
            max(int(msg[10:12], 16), 1) if signed else 1
        )
        return BMS._Response(int(msg[4:6], 16), value)

    def _ogt_command(self, reg: int, length: int) -> bytes:
        """Put together an scambled query to the BMS."""

        cmd: Final[str] = f"{self._header}{reg:0>2X}{length:0>2X}"
        self._log.debug("command: %s", cmd)

        return bytes(ord(cmd[i]) ^ self._key for i in range(len(cmd)))

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        result: BMSSample = {}

        for field in self._fields:
            # Use idx to get the register number (it was in the idx position)
            self._exp_reply = field.idx
            await self._await_msg(data=self._ogt_command(field.idx, field.size))
            if self._response.reg <= 0:
                raise BMSTimeoutError

            value = field.fct(self._response.value)
            result[field.key] = value
            self._log.debug(
                "decoded data: reg: %s (#%i), raw: %i, value: %s",
                field.key,
                field.idx,
                self._response.value,
                result.get(field.key),
            )

        # read cell voltages for type B battery
        if self._type == "B":
            for cell_reg in range(16):
                self._exp_reply = 63 - cell_reg
                await self._await_msg(data=self._ogt_command(63 - cell_reg, 2))
                if self._response.reg <= 0:
                    self._log.debug("cell count: %i", cell_reg)
                    break
                result.setdefault("cell_voltages", []).append(self._response.value / 1000)

        # remove remaining runtime if battery is charging
        if result.get("runtime") == 0xFFFF * 60:
            del result["runtime"]

        return result
