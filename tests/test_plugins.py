"""Test the common functionality of aiobmsble library plugins.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import importlib
import inspect
from pathlib import Path
import pkgutil
import random
from types import ModuleType
from typing import TYPE_CHECKING, Any, Final, TypeAliasType, get_args, get_type_hints

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.service import BleakGATTService
import pytest

import aiobmsble
from aiobmsble import PROBLEM_DEFAULTS, BatterySample, BMSProblem, BMSSample, PrbType
from aiobmsble.basebms import BaseBMS
from aiobmsble.plugin import BMSDp, BMSPackValue, BMSValue, CommonValue
from aiobmsble.test_data import bms_advertisements, ignore_advertisements
from aiobmsble.utils import _load_bms_plugins
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient
from tests.test_basebms import is_instance_of_type

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_SEVERITY_WORDS: Final[frozenset[str]] = frozenset(
    {
        "warning",
        "protection",
        "protect",
        "protected",
        "fault",
        "faulty",
        "failure",
        "alarm",
        "alarmed",
        "error",
    }
)


def test_advertisements_unique() -> None:
    """Check that each advertisement only matches one, the right BMS."""
    for adv, address, bms_real, _comments in bms_advertisements():
        for bms_under_test in _load_bms_plugins():
            supported: bool = bms_under_test.BMS.matches(adv, address)
            assert supported == (f"aiobmsble.bms.{bms_real}" == bms_under_test.__name__), (
                f"{adv} "
                f"{'incorrectly matches' if supported else 'does not match'} "
                f"{bms_under_test.__name__}!"
            )


def test_advertisements_ignore() -> None:
    """Check that each advertisement to be ignored is actually ignored."""
    for adv, address, reason, _comments in ignore_advertisements():
        for bms_under_test in _load_bms_plugins():
            supported: bool = bms_under_test.BMS.matches(adv, address)
            assert not supported, f"{adv} incorrectly matches {bms_under_test.__name__}! {reason=}"


def get_defined_methods(cls: type) -> list[str]:
    """Return method/property names defined directly in the class, in source order."""

    def first_lineno(obj: object) -> int | None:
        """Extract the first line number from a function/classmethod/staticmethod/property."""
        if inspect.isfunction(obj):
            return obj.__code__.co_firstlineno

        if isinstance(obj, (staticmethod, classmethod)):
            func: object = getattr(obj, "__func__", None)
            if inspect.isfunction(func):
                return func.__code__.co_firstlineno

        if isinstance(obj, property) and obj.fget and inspect.isfunction(obj.fget):
            return obj.fget.__code__.co_firstlineno

        return None

    methods: list[tuple[int, str]] = [
        (lineno, name)
        for name, obj in cls.__dict__.items()
        if (lineno := first_lineno(obj)) is not None
    ]

    return [name for _, name in sorted(methods)]


def _get_bms_subclasses() -> list[tuple[type[BaseBMS], str]]:
    """Find all subclasses of BaseBMS and their source files."""
    subclasses: list[tuple[type[BaseBMS], str]] = []

    # Find all subclasses of BaseBMS
    for _, module_name, _ in pkgutil.walk_packages(aiobmsble.__path__, aiobmsble.__name__ + "."):
        module: ModuleType = importlib.import_module(module_name)
        for _name, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BaseBMS) and obj is not BaseBMS:
                file_path: str = inspect.getsourcefile(obj) or "<unknown>"
                subclasses.append((obj, file_path))

    return subclasses


def test_subclass_method_order() -> None:
    """Verify subclass method override order matches the base class."""
    parent_methods: Final[list[str]] = get_defined_methods(BaseBMS)
    subclasses: list[tuple[type[BaseBMS], str]] = _get_bms_subclasses()

    assert subclasses, "No subclasses of BaseBMS found to test."

    for subclass, file_path in subclasses:
        subclass_methods: list[str] = get_defined_methods(subclass)

        # Only consider methods that override parent methods
        overridden: list[str] = [m for m in subclass_methods if m in parent_methods]

        # Expected relative order from parent
        expected_order: list[str] = [m for m in parent_methods if m in overridden]

        assert overridden == expected_order, (
            f"Method order mismatch in subclass {subclass.__name__}\n"
            f"File: {file_path}\n"
            f"Expected relative order: {expected_order}\n"
            f"Actual overridden order: {overridden}\n"
            f"All subclass methods: {subclass_methods}"
        )


async def test_stale_data_cleared(
    monkeypatch: pytest.MonkeyPatch, plugin_fixture: ModuleType
) -> None:
    """Verify that sustained max-size random notifications never raise BufferError.

    Delivers more _BLE_MAX_ATTR_SIZE chunks of random (invalid) data than the frame
    buffer can hold, to check that each plugin discards stale data instead of
    overflowing its buffer.
    """

    async def patch_init() -> None:
        """Skip the connection init to allow direct notification delivery."""

    monkeypatch.setattr("aiobmsble.basebms.BleakClient", MockBleakClient)

    bms: BaseBMS = plugin_fixture.BMS(generate_ble_device(name="MockChunk BMS"))
    # skip connection init (e.g. JK BMS overloads) to allow direct notification delivery
    monkeypatch.setattr(bms, "_init_connection", patch_init)

    char = BleakGATTCharacteristic(
        None, 1, "fff4", ["notify"], lambda: 512, BleakGATTService(None, 0, "fff0")
    )
    handler: Callable[..., Awaitable[None] | None] = bms._notification_handler
    rng = random.Random(42)

    # buffer capacity is max(_MAX_MSG_LEN, _BLE_MAX_ATTR_SIZE) * 2, so delivering
    # this many chunks overflows it unless stale data is cleared
    size = BaseBMS._BLE_MAX_ATTR_SIZE
    chunk_count = max(BaseBMS._MAX_MSG_LEN, size) // size + 2

    await bms._connect()
    try:
        for _ in range(chunk_count):
            try:
                if inspect.isawaitable(result := handler(char, bytearray(rng.randbytes(size)))):
                    await result
            except BufferError as exc:
                pytest.fail(f"{plugin_fixture.__name__}: {exc!r}")
    finally:
        await bms.disconnect()


def test_alive_interval_requires_alive_override() -> None:
    """Verify plugins with an alive interval override the keep-alive hook."""
    subclasses: list[tuple[type[BaseBMS], str]] = _get_bms_subclasses()

    for subclass, file_path in subclasses:
        if subclass._ALIVE_INTERVAL is not None:
            assert "_alive" in subclass.__dict__, (
                f"{subclass.__name__} sets _ALIVE_INTERVAL but does not override _alive\n"
                f"File: {file_path}"
            )


def test_problem_definitions() -> None:
    """Verify the problem definitions of all plugins are consistent."""
    for subclass, file_path in _get_bms_subclasses():
        prb_mask: int | None = getattr(subclass, "_PRB_MASK", None)
        seen: set[tuple[int, int | None]] = set()
        for prb_def in subclass._PROBLEMS:
            where: str = f"{file_path}: {prb_def}"
            assert prb_def.mask > 0, f"empty mask\n{where}"
            assert prb_def.value is None or not prb_def.value & ~prb_def.mask, (
                f"value outside of mask\n{where}"
            )
            assert prb_mask is None or not prb_def.mask & ~prb_mask, (
                f"definition is unreachable, bits are cleared by _PRB_MASK\n{where}"
            )
            assert (prb_def.mask, prb_def.value) not in seen, f"duplicate definition\n{where}"
            seen.add((prb_def.mask, prb_def.value))
            if prb_def.value is None:  # single flags must not overlap value coded fields
                assert not any(prb_def.mask & mask for mask, value in seen if value is not None), (
                    f"flag overlaps a value coded field\n{where}"
                )
            if prb_def.text:
                assert not any(word in prb_def.text.lower() for word in _SEVERITY_WORDS), (
                    f"text repeats the severity level, {BMSProblem!s} appends it\n{where}"
                )
                default: str = PROBLEM_DEFAULTS[prb_def.kind].text
                assert sorted(prb_def.text.lower().split()) != sorted(default.lower().split()), (
                    f"text duplicates the generic text of {prb_def.kind}\n{where}"
                )
            if prb_def.kind is PrbType.OTHER:
                assert prb_def.text, f"OTHER problem requires vendor specific text\n{where}"


def test_no_pragma_no_cover() -> None:
    """Check that BMS plugin files do not use pragma no cover declarations."""
    pragma_no_cover_files: list[tuple[str, int]] = []
    subclasses: list[tuple[type[BaseBMS], str]] = _get_bms_subclasses()

    # Check each subclass file for pragma no cover
    for _subclass, file_path_str in subclasses:
        file_path = Path(file_path_str)
        if file_path.exists():
            content: str = file_path.read_text()
            for line_num, line in enumerate(content.splitlines(), start=1):
                if "pragma" in line and "no cover" in line:
                    pragma_no_cover_files.append((file_path.name, line_num))

    assert not pragma_no_cover_files, f"Found pragma no cover in: {pragma_no_cover_files}"


def test_module_naming() -> None:
    """Check that each BMS plugin has a test module named tests/bms/test_<name>_bms.py."""
    tests_dir: Final[Path] = Path(__file__).parent / "bms"
    missing: list[str] = [
        plugin.__name__
        for plugin in _load_bms_plugins()
        if not (tests_dir / f"test_{plugin.__name__.rsplit('.', 1)[-1]}.py").is_file()
    ]
    assert not missing, f"Missing test module for plugins: {missing}"


def test_docs_naming() -> None:
    """Check that each BMS doc page is named docs/<name>_bms.md after its plugin module."""
    docs_dir: Final[Path] = Path(__file__).parent.parent / "docs"
    extra_docs: Final[tuple[str, ...]] = ("quickstart.md",)
    plugin_names: Final[set[str]] = {
        plugin.__name__.rsplit(".", 1)[-1] for plugin in _load_bms_plugins()
    }
    misnamed: list[str] = [
        doc.name
        for doc in sorted(docs_dir.glob("*.md"))
        if doc.name not in extra_docs and doc.stem not in plugin_names
    ]
    assert not misnamed, f"Doc pages not named docs/<plugin_module>.md: {misnamed}"


def _flatten_literal(alias: TypeAliasType) -> set[str]:
    """Return the literal values of a (possibly nested) type alias."""
    if isinstance(alias.__value__, TypeAliasType):
        return _flatten_literal(alias.__value__)
    values: set[str] = set()
    for arg in get_args(alias.__value__):
        if isinstance(arg, TypeAliasType):
            values |= _flatten_literal(arg)
        else:
            values.add(arg)
    return values


def test_value_literals_match_sample_types() -> None:
    """Check that the hand-maintained value Literals match the BatterySample and BMSSample keys."""
    common_keys: Final[set[str]] = set(get_type_hints(BatterySample))
    bms_keys: Final[set[str]] = set(get_type_hints(BMSSample)) - {"packs"}

    assert _flatten_literal(CommonValue) == common_keys
    assert _flatten_literal(BMSPackValue) == common_keys
    assert _flatten_literal(BMSValue) == bms_keys


def _iter_data_points(obj: object) -> list[BMSDp[Any]]:
    """Collect all BMSDp entries from (nested) tuples, lists and dicts."""
    if isinstance(obj, BMSDp):
        return [obj]
    entries: list[object] = []
    if isinstance(obj, dict):
        entries = list(obj.values())
    elif isinstance(obj, (tuple, list)):
        entries = list(obj)
    return [dp for item in entries for dp in _iter_data_points(item)]


def test_data_point_result_types() -> None:
    """Check that the conversion function of every BMSDp returns the type declared in BMSSample.

    The result type of `BMSDp.fct` is not visible to type checkers, so probe each one with
    boundary raw values. Inputs a conversion rejects (e.g. an unknown enum value) are skipped.
    """
    hints: Final[dict[str, Any]] = get_type_hints(BMSSample)
    probes: Final[tuple[int, ...]] = (0, 1, 2, 10, 100, 255, 1000, 0x7FFF, 0xFFFF, 0x7FFFFFFF)
    checked: int = 0

    for subclass, file_path in _get_bms_subclasses():
        for name, attr in vars(subclass).items():
            for dp in _iter_data_points(attr):
                # list fields (cells, temperatures) may be converted per element or as a list
                expected: Any = hints[dp.key]
                for raw in probes:
                    try:
                        value: Any = dp.fct(raw)
                    except (ValueError, KeyError, IndexError, ZeroDivisionError, TypeError):
                        continue
                    checked += 1
                    assert is_instance_of_type(value, expected), (
                        f"{subclass.__name__}.{name}: {dp.key}({raw}) returns "
                        f"{type(value).__name__}, expected {expected}\n{file_path}"
                    )

    assert checked, "No BMSDp conversion was checked."
