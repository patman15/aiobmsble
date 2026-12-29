"""Asynchronous library to query battery management systems (BMS) via Bluetooth LE.

This library is intended to query data from battery management systems
that use Bluetooth LE. Stand-alone usage is possible in any Python environment
(with necessary dependencies installed).

**Warning:** BMS readings are telemetry only. Do not use them to control actions that
are safety relevant, e.g. prevent battery damage, overheating, or fire.

.. include:: ../docs/quickstart.md

## Modules

- `aiobmsble`: data types returned by a BMS (`BMSSample`, `BMSInfo`, `BMSLimits`, ...)
  and the connection configuration `BMSConfig`.
- `aiobmsble.basebms`: `aiobmsble.basebms.BaseBMS`, the interface all BMS classes implement.
- `aiobmsble.exceptions`: errors raised by BMS operations, also exported here.
- `aiobmsble.utils`: helpers to find the BMS class for a device (`identify()`,
  `get_bms_cls()`, `available_bms()`), convert advertisement
  dictionaries (`adv_dict_to_advdata()`), and summarize problems (`problem_levels()`).
- `aiobmsble.bms`: the BMS plugin modules, one per supported protocol.
- `aiobmsble.test_data`: recorded advertisements for integration tests.
- `aiobmsble.plugin`: types for plugin authors.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from enum import IntEnum, StrEnum, auto, unique
from importlib.metadata import PackageNotFoundError, version
from types import MappingProxyType
from typing import Final, NamedTuple, TypedDict, final, overload, override

from aiobmsble.exceptions import (
    BMSAuthError,
    BMSCommandRejectedError,
    BMSConfigError,
    BMSConnectionError,
    BMSDataError,
    BMSError,
    BMSTimeoutError,
    BMSUnsupportedError,
)

__all__: list[str] = [
    "PROBLEM_DEFAULTS",
    "BMSAuthError",
    "BMSCommandRejectedError",
    "BMSConfig",
    "BMSConfigError",
    "BMSConnectionError",
    "BMSDataError",
    "BMSError",
    "BMSInfo",
    "BMSLimits",
    "BMSMode",
    "BMSProblem",
    "BMSSample",
    "BMSTimeoutError",
    "BMSUnsupportedError",
    "BatterySample",
    "Limit",
    "PackSample",
    "PrbDefault",
    "PrbType",
    "Severity",
    "TSKind",
    "TempSensor",
    "Threshold",
    "__version__",
]

__version__: str = "0.0.0.dev0"
with suppress(PackageNotFoundError):
    __version__ = version("aiobmsble")


@unique
class BMSMode(StrEnum):
    """Enumeration of BMS modes (value = stable key)."""

    UNKNOWN = auto()
    BULK = auto()
    ABSORPTION = auto()
    FLOAT = auto()


@unique
class TSKind(StrEnum):
    """Enumeration of temperature sensor source types (value = stable key)."""

    GENERIC = auto()
    CELL = auto()
    CELL_MAX = auto()
    CELL_MIN = auto()
    MOSFET = auto()
    PCB = auto()
    HEATER = auto()
    BALANCER = auto()
    AMBIENT = auto()


@dataclass(frozen=True, slots=True)
class TempSensor:
    """Represents a temperature sensor reading from the BMS.

    Instances compare equal to plain numbers by value, but to other `TempSensor`
    instances by value and type. Ordering (`<`, `max()`, ...) uses the value only.
    Conversion (`float()`, `int()`, `round()`) operates on the value and returns
    plain numbers.

    Note: equality is not transitive. For example, `TempSensor(1, CELL) == 1` and
    `1 == TempSensor(1, GENERIC)` are both `True`, yet
    `TempSensor(1, CELL) != TempSensor(1, GENERIC)`. Do not rely on transitivity
    when comparing mixed sensor types and plain numbers. Hashing uses the value only,
    so sensors of different types with equal values may share a hash bucket.
    """

    value: float
    kind: TSKind = TSKind.GENERIC

    @override
    def __eq__(self, other: object) -> bool:
        """Compare against other TempSensor including type or int, float."""

        if isinstance(other, TempSensor):
            return (self.kind, self.value) == (other.kind, other.value)
        if isinstance(other, (int, float)) and not isinstance(other, bool):
            return self.value == other
        return NotImplemented

    def __float__(self) -> float:
        """Return the temperature value as a float."""
        return float(self.value)

    def __int__(self) -> int:
        """Return the temperature value truncated to an int."""
        return int(self.value)

    @overload
    def __round__(self) -> int: ...

    @overload
    def __round__(self, ndigits: int) -> float: ...

    def __round__(self, ndigits: int | None = None) -> int | float:
        """Round the temperature value, as `round()` does for numbers."""
        if ndigits is None:
            return round(self.value)
        return round(self.value, ndigits)

    @override
    def __format__(self, format_spec: str) -> str:
        """Format the temperature value, delegating to the underlying number."""
        return format(self.value, format_spec)

    @staticmethod
    def _cmp_value(other: object) -> float | None:
        if isinstance(other, TempSensor):
            return other.value
        if isinstance(other, (int, float)) and not isinstance(other, bool):
            return other
        return None

    def __lt__(self, other: object) -> bool:
        """Compare temperature value."""
        if (val := self._cmp_value(other)) is None:
            return NotImplemented
        return self.value < val

    def __le__(self, other: object) -> bool:
        """Compare temperature value."""
        if (val := self._cmp_value(other)) is None:
            return NotImplemented
        return self.value <= val

    def __gt__(self, other: object) -> bool:
        """Compare temperature value."""
        if (val := self._cmp_value(other)) is None:
            return NotImplemented
        return self.value > val

    def __ge__(self, other: object) -> bool:
        """Compare temperature value."""
        if (val := self._cmp_value(other)) is None:
            return NotImplemented
        return self.value >= val

    @override
    def __hash__(self) -> int:
        """Hash the TempSensor based on its value (consistent with equality to numbers)."""
        return hash(self.value)

    @override
    def __repr__(self) -> str:
        """Return an evaluable representation, omitting the default kind."""
        if self.kind is TSKind.GENERIC:
            return f"{self.__class__.__name__}({self.value!r})"
        return f"{self.__class__.__name__}({self.value!r}, {TSKind.__name__}.{self.kind.name})"


@unique
class Severity(IntEnum):
    """Problem severity, ordered so that max() yields the worst level."""

    OK = 0
    INFO = 1  # operating state notice, no limit violated
    WARN = 2  # limit approached, BMS still operational
    PROTECT = 3  # protection tripped, charging and/or discharging inhibited
    FAULT = 4  # hardware/internal failure


@unique
class PrbType(StrEnum):
    """Generic problem categories (value = stable key)."""

    CELL_OV = auto()
    CELL_UV = auto()
    PACK_OV = auto()
    PACK_UV = auto()
    CELL_IMBALANCE = auto()
    CHARGE_OC = auto()
    DISCHARGE_OC = auto()
    SHORT_CIRCUIT = auto()
    CHARGE_OT = auto()
    CHARGE_UT = auto()
    DISCHARGE_OT = auto()
    DISCHARGE_UT = auto()
    FET_OT = auto()
    FET_UT = auto()
    SYSTEM_OT = auto()
    SYSTEM_UT = auto()
    LOW_SOC = auto()
    FET_LOCKED = auto()
    FET_FAILURE = auto()
    AFE_FAILURE = auto()
    CELL_FAILURE = auto()
    SENSOR_FAILURE = auto()
    COMM_FAILURE = auto()
    FUSE_BLOWN = auto()
    OTHER = auto()  # vendor specific, requires BMSPrbDef.text
    UNKNOWN = auto()  # bit set but not described by the plugin


class PrbDefault(NamedTuple):
    """Default severity and human readable description of a problem type."""

    level: Severity
    text: str


PROBLEM_DEFAULTS: Final[Mapping[PrbType, PrbDefault]] = MappingProxyType(
    {
        PrbType.CELL_OV: PrbDefault(Severity.PROTECT, "Cell overvoltage"),
        PrbType.CELL_UV: PrbDefault(Severity.PROTECT, "Cell undervoltage"),
        PrbType.PACK_OV: PrbDefault(Severity.PROTECT, "Pack overvoltage"),
        PrbType.PACK_UV: PrbDefault(Severity.PROTECT, "Pack undervoltage"),
        PrbType.CELL_IMBALANCE: PrbDefault(Severity.WARN, "Cell voltage imbalance"),
        PrbType.CHARGE_OC: PrbDefault(Severity.PROTECT, "Charge overcurrent"),
        PrbType.DISCHARGE_OC: PrbDefault(Severity.PROTECT, "Discharge overcurrent"),
        PrbType.SHORT_CIRCUIT: PrbDefault(Severity.PROTECT, "Short circuit"),
        PrbType.CHARGE_OT: PrbDefault(Severity.PROTECT, "Charge overtemperature"),
        PrbType.CHARGE_UT: PrbDefault(Severity.PROTECT, "Charge undertemperature"),
        PrbType.DISCHARGE_OT: PrbDefault(Severity.PROTECT, "Discharge overtemperature"),
        PrbType.DISCHARGE_UT: PrbDefault(Severity.PROTECT, "Discharge undertemperature"),
        PrbType.FET_OT: PrbDefault(Severity.PROTECT, "MOSFET overtemperature"),
        PrbType.FET_UT: PrbDefault(Severity.PROTECT, "MOSFET undertemperature"),
        # examples for SYSTEM_*: ambient, PCB, board, battery temperature. NOT: MOSFET temperature
        PrbType.SYSTEM_OT: PrbDefault(Severity.PROTECT, "System overtemperature"),
        PrbType.SYSTEM_UT: PrbDefault(Severity.PROTECT, "System undertemperature"),
        PrbType.LOW_SOC: PrbDefault(Severity.WARN, "Low state of charge"),
        PrbType.FET_LOCKED: PrbDefault(Severity.INFO, "MOSFET locked"),
        PrbType.FET_FAILURE: PrbDefault(Severity.FAULT, "MOSFET"),
        PrbType.AFE_FAILURE: PrbDefault(Severity.FAULT, "Analog front-end"),
        PrbType.CELL_FAILURE: PrbDefault(Severity.FAULT, "Cell"),
        PrbType.SENSOR_FAILURE: PrbDefault(Severity.FAULT, "Sensor"),
        PrbType.COMM_FAILURE: PrbDefault(Severity.FAULT, "Internal communication"),
        PrbType.FUSE_BLOWN: PrbDefault(Severity.FAULT, "Fuse blown"),
        PrbType.OTHER: PrbDefault(Severity.WARN, "Other problem"),
        PrbType.UNKNOWN: PrbDefault(Severity.WARN, "Unknown problem"),
    }
)
"""Default severity and description per problem type (read-only)."""


@final
@dataclass(frozen=True, slots=True, init=False)
class BMSProblem:
    """Decoded problem reported by the BMS."""

    kind: PrbType
    """Generic problem category."""
    level: Severity
    """Severity of the problem."""
    text: str
    """Human readable (vendor specific) description."""

    def __init__(self, kind: PrbType, level: Severity | None = None, text: str = "") -> None:
        """Create a problem, omitted level and text default to those of the problem kind."""
        default: Final[PrbDefault] = PROBLEM_DEFAULTS[kind]
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "level", default.level if level is None else level)
        object.__setattr__(self, "text", text or default.text)

    @override
    def __str__(self) -> str:
        """Return human readable representation."""
        return f"{self.text} ({self.level.name.lower()})"

    @override
    def __repr__(self) -> str:
        """Return compact representation for logging."""
        return f"{self.__class__.__name__}({self.kind.name}, {self.level.name}, {self.text!r})"


class BatterySample(TypedDict, total=False):
    """Common fields for battery samples.

    Units: voltage [V], current [A], charge [Ah], energy [Wh], power [W], temperature [°C],
    level/health [%]. Current and power are positive while charging.
    Only fields that the BMS provides (or that can be derived) are present.
    """

    battery_level: float  # [%]
    battery_health: float  # [%]
    cell_count: int  # [#]
    cell_voltages: list[float]  # [V]
    current: float  # [A] (positive: charging)
    cycles: int  # [#]
    cycle_charge: float  # [Ah]
    cycle_energy: float  # [Wh]
    delta_cell_voltage: float  # [V]
    design_capacity: int  # [Ah]
    full_charge: float  # [Ah] full charge capacity (FCC)
    power: float  # [W] (positive: charging)
    temp_count: int  # [#]
    temperatures: list[TempSensor]  # [°C]
    voltage: float  # [V]


class PackSample(BatterySample, total=False):
    """Dictionary representing a sample of a battery sub-system."""

    # check pace_bms.py before adding items


class BMSSample(BatterySample, total=False):
    """Dictionary representing a sample of battery management system (BMS) data.

    Fields that the BMS cannot provide (and that cannot be derived) are absent;
    check presence with `in` or `.get()` rather than assuming a default.

    The `problems` key has a special meaning, because it is only set when the BMS
    can report problems:

    - absent: the BMS does not decode problems (it defines no `_PROBLEMS` table) and
      no sanity check failed. Consumers must not treat a missing key as "no problems".
    - empty list: the BMS decoded its problem code and reported no problem, and no
      sanity check failed.
    - non-empty list: decoded `problem_code` entries and/or failed value sanity checks
      (also for packs, with a `Pack N:` prefix in the text).

    Note that `_add_missing_values()` and the sanity checks can set `problems` even
    for BMSs that do not decode a `problem_code`, so a present key does not prove
    that the BMS itself reported problems.
    """

    # BMS-specific fields
    battery_charging: bool  # True: battery charging
    battery_mode: BMSMode  # BMS charging mode
    problem: bool  # True: problem detected
    runtime: int  # [s]

    # detailed information
    balancer: bool  # True: balancing active
    balancing_cells: int  # bit mask of cells being balanced, bit 0 = cell 1
    balance_current: float  # [A]
    heater_current: float  # [A]
    total_charge: int  # [Ah], lifetime amount discharged out of the battery
    pack_count: int  # [#]
    problem_code: int  # BMS specific code, 0 no problem
    problems: list[BMSProblem]  # decoded problem_code and failed value sanity checks

    # BMS switches
    charge_mosfet: bool  # True: enabled
    discharge_mosfet: bool  # True: enabled
    heater: bool  # True: enabled/heating

    # battery pack data
    packs: list[PackSample]  # data from battery sub-systems


@dataclass(frozen=True, slots=True, kw_only=True)
class BMSConfig:
    """Configuration for the BMS (connection)."""

    keep_alive: bool = True
    """Keep the connection open between calls (faster, more stable)."""
    secret: str = ""
    """Application level secret/PIN, only accepted if the BMS class sets `ACCEPT_SECRET`."""

    @override
    def __repr__(self) -> str:
        """Represent the config without exposing the secret value."""
        return f"BMSConfig(keep_alive={self.keep_alive}, secret_set={self.secret != ''})"


class BMSInfo(TypedDict, total=False):
    """Human readable information about the BMS device."""

    fw_version: str
    manufacturer: str
    model: str
    model_id: str
    name: str
    serial_number: str
    sw_version: str
    hw_version: str


@unique
class Limit(StrEnum):
    """Protection functions a BMS may implement (value = stable key)."""

    # cell voltage
    CELL_OVP = auto()
    CELL_UVP = auto()
    # pack voltage
    PACK_OVP = auto()
    PACK_UVP = auto()
    # current
    CHARGE_OCP = auto()
    DISCHARGE_OCP = auto()
    # temperature
    CHARGE_OTP = auto()
    CHARGE_UTP = auto()
    DISCHARGE_OTP = auto()
    DISCHARGE_UTP = auto()
    FET_OTP = auto()
    FET_UTP = auto()


@dataclass(frozen=True, slots=True, kw_only=True)
class Threshold:
    """A single protection threshold as configured in the BMS.

    Trip/release points at which the BMS activates/releases a protection.
    They are not the operating envelope of the battery and must not be used as
    charger/inverter set points.
    """

    trip: float
    """Trip point [V, A, °C]."""
    release: float | None = None
    """Recovery point, if reported."""
    delay: float | None = None
    """Trip delay [s], if reported."""


class BMSLimits(dict[Limit, Threshold]):
    """Thresholds configured in the BMS, returned by `aiobmsble.basebms.BaseBMS.limits()`."""

    @override
    def __str__(self) -> str:
        """Return limits with stable, human-readable limit names."""
        entries = ", ".join(f"'{key.value!s}': {threshold}" for key, threshold in self.items())
        return f"{{{entries}}}"
