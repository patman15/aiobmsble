"""Plugin-author API for aiobmsble: types and helpers to implement BMS plugins.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.metadata import PackageMetadata, PackageNotFoundError, metadata
from itertools import takewhile
from typing import Any, Final, Literal, TypedDict

from bleak.uuids import normalize_uuid_str
from crcmod.predefined import mkPredefinedCrcFun

from aiobmsble import BMSProblem, Limit, PrbType, Severity, TSKind

__all__: list[str] = [
    "BUG_REPORTS_URL",
    "HEX_UPPER",
    "UINT8_MAX",
    "UINT16_MAX",
    "BMSDp",
    "BMSPackValue",
    "BMSPrbDef",
    "BMSValue",
    "CellDp",
    "CommonValue",
    "GattDef",
    "LimitDp",
    "MatcherPattern",
    "TempDp",
    "ThresholdAttr",
    "b2str",
    "crc8",
    "crc_modbus",
    "crc_sum",
    "crc_xmodem",
    "decode_problems",
    "lrc_modbus",
    "lstr2int",
    "swap32",
]

# unsigned integer limits used for range checks
UINT8_MAX: Final[int] = 0xFF
UINT16_MAX: Final[int] = 0xFFFF
# uppercase hexadecimal digit bytes used for validating hex-encoded frames
HEX_UPPER: Final[frozenset[int]] = frozenset(b"0123456789ABCDEF")


def _bug_reports_url() -> str:
    """Read the "Bug Reports" URL from the installed package metadata."""
    try:
        meta: Final[PackageMetadata] = metadata("aiobmsble")
    except PackageNotFoundError:
        return ""
    for entry in meta.get_all("Project-URL") or []:
        name, _, target = str(entry).partition(",")
        if name.strip() == "Bug Reports":
            return target.strip()
    return ""


BUG_REPORTS_URL: Final[str] = _bug_reports_url()
"""URL for reporting bug reports (from pyproject.toml `[project.urls]`)."""

type CommonValue = Literal[
    "battery_health",
    "battery_level",
    "cell_count",
    "cell_voltages",
    "current",
    "cycle_energy",
    "cycle_charge",
    "cycles",
    "delta_cell_voltage",
    "design_capacity",
    "power",
    "temp_count",
    "temperatures",
    "voltage",
]

type BMSValue = Literal[
    CommonValue,
    "battery_charging",
    "battery_mode",
    "total_charge",
    "problem",
    "runtime",
    "balancer",
    "balancing_cells",
    "balance_current",
    "heater_current",
    "pack_count",
    "problem_code",
    "problems",
    "charge_mosfet",
    "discharge_mosfet",
    "heater",
]

type BMSPackValue = CommonValue


@dataclass(frozen=True, slots=True)
class BMSPrbDef:
    """Map (a field of) a BMS problem code to a generic problem."""

    mask: int  # bit(s) of problem_code to evaluate
    kind: PrbType
    level: Severity | None = None  # None: default level of kind, see BMSProblem
    value: int | None = None  # None: any bit of mask set, else (code & mask) == value
    text: str = ""  # vendor specific description, empty: generic text of kind

    def matches(self, code: int) -> bool:
        """Return True if this definition applies to the problem code."""
        hit: Final[int] = code & self.mask
        if self.value is None:
            return bool(hit)
        return hit == self.value


@dataclass(frozen=True, slots=True)
class BMSDp[K: (BMSValue, BMSPackValue)]:
    """Representation of main BMS data point."""

    key: K
    pos: int  # position within the message
    size: int  # size in bytes
    signed: bool  # signed value
    fct: Callable[[int], Any] = lambda x: x  # conversion function (default do nothing)
    idx: int = -1  # array index containing the message to be parsed


@dataclass(frozen=True, slots=True)
class CellDp:
    """Location and conversion of a cell voltage array in a raw frame."""

    start: int  # byte offset of the first cell
    values: int = 1  # number of cells to read
    size: int = 2  # size in bytes per cell
    gap: int = 0  # bytes to skip between cells
    byteorder: Literal["little", "big"] = "big"  # byte order of the values
    divider: int = 1000  # raw value divided by, e.g. 1000 (mV -> V)


@dataclass(frozen=True, slots=True)
class TempDp:
    """Location and conversion of a temperature sensor array in a raw frame."""

    start: int  # byte offset of the first sensor
    values: int = 1  # number of sensors to read
    size: int = 2  # size in bytes per sensor
    gap: int = 0  # bytes to skip between sensors
    byteorder: Literal["little", "big"] = "big"  # byte order of the values
    signed: bool = True  # signed value
    offset: float = 0.0  # raw value shifted by before division (e.g. Kelvin 273.15)
    divider: int = 1  # raw value divided by, e.g. 10 (°C x 10 -> °C)
    types: tuple[TSKind, ...] = ()  # sensor types in parsing sequence, empty: GENERIC


type ThresholdAttr = Literal["trip", "release", "delay"]


@dataclass(frozen=True, slots=True)
class LimitDp:
    """Location and conversion of one threshold value in a raw frame."""

    prot: Limit
    attr: ThresholdAttr
    pos: int  # byte offset in frame
    size: int = 2  # size in bytes
    scale: float = 1.0  # value = raw * scale - offset
    offset: float = 0.0
    signed: bool = False
    invalid: int | None = None  # sentinel raw value meaning "disabled"


@dataclass(frozen=True, slots=True)
class GattDef:
    """GATT services and characteristics used to communicate with a BMS.

    Service UUIDs are normalized with `bleak.uuids.normalize_uuid_str()` upon initialization,
    so that `services` always holds the 128-bit lower-case string form.
    """

    services: tuple[str, ...]  # UUIDs of the services required by the BMS
    rx: str  # UUID (16/32/128-bit) of the characteristic providing notifications
    tx: str | None = None  # UUID (16/32/128-bit) of the write characteristic, None: receive-only

    def __post_init__(self) -> None:
        """Normalize the service UUIDs."""
        object.__setattr__(
            self, "services", tuple(normalize_uuid_str(uuid) for uuid in self.services)
        )


class MatcherPattern(TypedDict, total=False):
    """Optional patterns that can match Bleak advertisement data.

    All given keys must match (logical AND); omitted keys are not checked.

    - `service_data_uuid`: an empty string requires that the advertisement carries no service data.
    - `manufacturer_data_start`: only evaluated together with `manufacturer_id`.
    - `connectable`: compared to the `connectable` attribute of the advertisement, which
      is only provided by some Bluetooth stacks (e.g. Home Assistant); if the attribute is
      missing, the advertisement is treated as connectable.
    - `local_name`: case-sensitive.
    """

    local_name: str  # name pattern that supports Unix shell-style wildcards
    manufacturer_data_start: list[int]  # start bytes of manufacturer data
    manufacturer_id: int  # required manufacturer ID
    oui: str  # required OUI "AA:BB:CC" (case-insensitive), the first 3 MAC bytes
    service_data_uuid: str  # service data for the service UUID
    service_uuid: str  # 128-bit UUID that the device must advertise
    connectable: bool  # True if active connections to the device are required


def decode_problems(code: int, defs: Iterable[BMSPrbDef]) -> list[BMSProblem]:
    """Translate a BMS problem code into generic problems.

    Bits not explained by a matching definition are reported as UNKNOWN problems: a
    value coded field (definitions with `value`) holding an undefined value is reported
    once with its value, any other bit is reported individually. Problems with the same
    kind and text are reported once, with the highest severity.

    Args:
        code: BMS specific problem code, 0 means no problem
        defs: definitions mapping (fields of) the code to generic problems

    Returns:
        List of decoded problems in order of first occurrence

    """
    problems: list[BMSProblem] = []
    explained: int = 0
    fields: dict[int, bool] = {}  # mask of value coded field: definition matched
    for d in defs:
        hit: bool = d.matches(code)
        if d.value is not None:
            fields[d.mask] = fields.get(d.mask, False) or hit
        if hit:
            explained |= d.mask
            problems.append(BMSProblem(d.kind, d.level, d.text))
    unknown: Final[str] = BMSProblem(PrbType.UNKNOWN).text
    for mask, matched in fields.items():
        if not matched and code & mask:
            explained |= mask
            value: int = (code & mask) >> ((mask & -mask).bit_length() - 1)
            problems.append(BMSProblem(PrbType.UNKNOWN, text=f"{unknown} value {value:#04x}"))
    remaining: Final[int] = code & ~explained
    problems.extend(
        BMSProblem(PrbType.UNKNOWN, text=f"{unknown} bit {bit}")
        for bit in range(remaining.bit_length())
        if remaining >> bit & 1
    )
    # deduplicate problems by kind and text
    worst: dict[tuple[PrbType, str], BMSProblem] = {}
    for problem in problems:
        key: tuple[PrbType, str] = (problem.kind, problem.text)
        if key not in worst or problem.level > worst[key].level:
            worst[key] = problem
    return list(worst.values())


def b2str(b: bytes | bytearray) -> str:
    """Decode bytes to string, stopping at the first non-printable character."""
    s: Final[str] = b.decode("ascii", errors="ignore")
    for i, c in enumerate(s):
        if not c.isprintable():
            return s[:i].strip()
    return s.strip()


def lstr2int(string: str) -> int:
    """Convert the beginning of a string to an integer, till first non-digit is found.

    Args:
        string: string starting with the number to convert

    Returns:
        value of the leading digits

    Raises:
        ValueError: if the string does not start with a digit

    """
    return int("".join(takewhile(str.isdigit, string)))


def swap32(value: int, *, signed: bool = False) -> int:
    """Swap high and low 16bit in 32bit integer."""
    value = ((value >> 16) & 0xFFFF) | (value & 0xFFFF) << 16
    if signed and value & 0x80000000:
        value -= 0x100000000
    return value


_CRC_MODBUS: Final = mkPredefinedCrcFun("modbus")


def crc_modbus(data: bytes | bytearray) -> int:
    """Calculate CRC-16/MODBUS."""
    return _CRC_MODBUS(data)


def lrc_modbus(data: bytes | bytearray) -> int:
    """Calculate MODBUS LRC."""
    return ((sum(data) ^ 0xFFFF) + 1) & 0xFFFF


_CRC_XMODEM: Final = mkPredefinedCrcFun("xmodem")


def crc_xmodem(data: bytes | bytearray) -> int:
    """Calculate CRC-16-CCITT XMODEM."""
    return _CRC_XMODEM(data)


_CRC8_MAXIM: Final = mkPredefinedCrcFun("crc-8-maxim")


def crc8(data: bytes | bytearray) -> int:
    """Calculate CRC-8/MAXIM-DOW."""
    return _CRC8_MAXIM(data)


def crc_sum(data: bytes | bytearray, size: int = 1) -> int:
    """Calculate the sum of the data bytes truncated to the specified size.

    Args:
        data: the input data for which the sum is to be calculated
        size: the size of the sum in bytes (default: 1)

    Returns:
        Sum of all bytes modulo 2^(8 * size)

    """
    return sum(data) & ((1 << (8 * size)) - 1)
