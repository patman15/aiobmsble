"""Utility/Support functions for aiobmsble.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from collections.abc import Iterable, Iterator, Mapping, Sequence
from functools import cache
import importlib
import json
import math
import pkgutil
from string import hexdigits
from types import ModuleType
from typing import Any, Final, cast, override

from bleak.backends.scanner import AdvertisementData

from aiobmsble import BMSProblem, PrbType, Severity, TempSensor, Threshold
from aiobmsble.basebms import BaseBMS
import aiobmsble.bms
from aiobmsble.exceptions import BMSConfigError

__all__: list[str] = [
    "BMSJSONEncoder",
    "adv_dict_to_advdata",
    "available_bms",
    "get_bms_cls",
    "identify",
    "problem_levels",
]

_MODULE_POSTFIX: Final[str] = "_bms"

# MAC address has 6 colon-separated 2-hex-char parts
_MAC_PARTS: Final[int] = 6
_MAC_PART_LEN: Final[int] = 2


def _platform_data(pdata: Sequence[Any]) -> tuple[Any, ...]:
    """Validate platform data, the first entry needs to be a MAC address."""
    if not isinstance(pdata[0], str):
        msg = "first entry of platform_data needs to be string."
        raise BMSConfigError(msg)
    parts: Final[list[str]] = pdata[0].split(":")
    if not (
        len(parts) == _MAC_PARTS
        and all(len(part) == _MAC_PART_LEN and all(c in hexdigits for c in part) for part in parts)
    ):
        msg = "first entry of platform_data only accepts MAC addresses"
        raise BMSConfigError(msg)
    return tuple(pdata)


def adv_dict_to_advdata(adv_dict: Mapping[str, Any]) -> AdvertisementData:
    """Generate an AdvertisementData instance from a JSON dictionary.

    Args:
        adv_dict: advertisement fields, e.g. `local_name`, `manufacturer_data`
            (hex strings or bytes), `service_data`, `service_uuids`.

    Returns:
        Advertisement usable with `identify()`.

    Raises:
        BMSConfigError: If the dictionary is malformed.

    """
    advertisement_data_defaults: Final[dict[str, Any]] = {
        "local_name": None,
        "manufacturer_data": {},
        "service_data": {},
        "service_uuids": [],
        "rssi": -127,
        "platform_data": ((),),
        "tx_power": None,
    }

    try:
        val_dict: dict[str, Any] = dict(adv_dict)
        if "manufacturer_data" in adv_dict:
            val_dict["manufacturer_data"] = {
                int(k): bytes.fromhex(v) if isinstance(v, str) else v
                for k, v in adv_dict["manufacturer_data"].items()
            }
        if "service_data" in adv_dict:
            val_dict["service_data"] = {
                k: bytes.fromhex(v) if isinstance(v, str) else v
                for k, v in adv_dict["service_data"].items()
            }
        if "platform_data" in adv_dict:
            val_dict["platform_data"] = _platform_data(adv_dict["platform_data"])

        return AdvertisementData(**(advertisement_data_defaults | val_dict))
    except BMSConfigError:
        raise
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        msg = "Invalid advertisement data."
        raise BMSConfigError(msg) from exc


@cache
def _load_bms_plugins() -> frozenset[ModuleType]:
    """Discover and load all available Battery Management System (BMS) plugin modules.

    This function scans the 'aiobmsble/bms' directory for all Python modules,
    dynamically imports each discovered module, and returns a frozenset containing
    the imported module objects required to end with "_bms" and be subclass of BaseBMS.

    Blocking (imports plugin modules); from async code use `identify()`/`get_bms_cls()` or
    run it in an executor.

    Returns:
        A frozenset of imported BMS plugin modules.

    Raises:
        ImportError: If a module cannot be imported.
        OSError: If the plugin directory cannot be accessed.
        AttributeError: If a discovered module does not define a 'BMS' class.
        TypeError: If a discovered module does not define a valid BMS class.

    """

    modules: set[ModuleType] = set()
    for _, module_name, _ in pkgutil.iter_modules(aiobmsble.bms.__path__):
        if not module_name.endswith(_MODULE_POSTFIX):
            continue

        module: ModuleType = importlib.import_module(f"aiobmsble.bms.{module_name}")
        if not issubclass(module.BMS, BaseBMS):
            continue

        modules.add(module)

    return frozenset(modules)


async def get_bms_cls(bms_type: str) -> type[BaseBMS] | None:
    """Return the BMS class identified by its BMS type.

    Args:
        bms_type: BMS type, i.e. the plugin module name, e.g. `dummy_bms`

    Returns:
        The BMS class if found, None otherwise.

    """
    if not bms_type.endswith(_MODULE_POSTFIX):
        return None
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    try:
        bms_module: ModuleType = await loop.run_in_executor(
            None, importlib.import_module, f"aiobmsble.bms.{bms_type}"
        )
    except ModuleNotFoundError:
        return None

    bms_class: Any = getattr(bms_module, "BMS", None)
    if not (isinstance(bms_class, type) and issubclass(bms_class, BaseBMS)):
        return None

    return bms_class


def available_bms() -> frozenset[type[BaseBMS]]:
    """Return all available BMS classes.

    Blocking (imports plugin modules); from async code use `identify()`/`get_bms_cls()` or
    run it in an executor.
    """
    return frozenset(bms_module.BMS for bms_module in _load_bms_plugins())


async def identify(adv: AdvertisementData, address: str) -> list[type[BaseBMS]]:
    """Return the BMS classes matching the given advertisement.

    Currently at most one class matches. This might change in the future, if BMSs
    cannot be distinguished uniquely using their Bluetooth advertisement / OUI
    (Organizationally Unique Identifier).

    Args:
        adv: The advertisement data to match against available BMS plugins.
        address: Bluetooth device address to check OUI against, format: "00:11:22:aa:bb:cc"

    Returns:
        A list of matching BMS class(es) if found, an empty list otherwise.

    """
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    bms_classes: frozenset[type[BaseBMS]] = await loop.run_in_executor(None, available_bms)
    return [bms_class for bms_class in bms_classes if bms_class.matches(adv, address)]


def problem_levels(problems: Iterable[BMSProblem]) -> dict[PrbType, Severity]:
    """Reduce decoded problems to the worst severity per problem type.

    A BMS can report the same problem type more than once, e.g. as warning and as
    protection. Consumers that track one level per type can use this reduction.

    Note that `problems` must come from a `BMSSample["problems"]` that was actually
    populated: if the key is absent the BMS does not decode problems, and passing
    nothing there is not the same as passing an empty list (which means "no problems").

    Args:
        problems: decoded problems, e.g. `BMSSample["problems"]`

    Returns:
        Worst level of each reported problem type

    """
    levels: dict[PrbType, Severity] = {}
    for problem in problems:
        levels[problem.kind] = max(problem.level, levels.get(problem.kind, Severity.OK))
    return levels


def _as_mapping(obj: object) -> object:
    """Convert aiobmsble dataclass-like types to mappings, pass other objects through."""
    if isinstance(obj, TempSensor):
        return {"value": obj.value, "kind": obj.kind.value}
    if isinstance(obj, BMSProblem):
        return {"kind": obj.kind.value, "level": obj.level.name.lower(), "text": obj.text}
    if isinstance(obj, Threshold):
        return {"trip": obj.trip, "release": obj.release, "delay": obj.delay}
    return obj


def _jsonable(obj: object) -> object:
    """Convert aiobmsble data types and non-finite floats to JSON compatible values."""
    obj = _as_mapping(obj)
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, Mapping):
        mapping: Mapping[Any, Any] = obj  # pyright: ignore[reportUnknownVariableType]
        return {key: _jsonable(val) for key, val in mapping.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(val) for val in cast("Sequence[Any]", obj)]
    return obj


class BMSJSONEncoder(json.JSONEncoder):
    """JSON encoder for `aiobmsble.BMSSample` and `aiobmsble.BMSLimits`.

    Usage: `json.dumps(sample, cls=BMSJSONEncoder)`.

    Representation of the non-trivial types:

    - `aiobmsble.TempSensor`: `{"value": 25.0, "kind": "mosfet"}`
    - `aiobmsble.BMSProblem`: `{"kind": "cell_ov", "level": "protect", "text": "Cell overvoltage"}`
    - `aiobmsble.Threshold`: `{"trip": 4.2, "release": null, "delay": null}`
    - enumerations: their (stable) string value
    - `NaN` and infinite floats: `null`, so that the output is strict JSON
    """

    @override
    def iterencode(self, o: Any, _one_shot: bool = False) -> Iterator[str]:
        """Encode `o` after converting aiobmsble types, see `json.JSONEncoder`."""
        return super().iterencode(_jsonable(o), _one_shot)
