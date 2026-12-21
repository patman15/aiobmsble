"""Test the aiobmsble library utility functions.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from collections.abc import Generator
import json
from types import ModuleType
from typing import Any, Final

import pytest

from aiobmsble import (
    BMSMode,
    BMSProblem,
    BMSSample,
    Limit,
    PrbType,
    Severity,
    TempSensor,
    Threshold,
    TSKind,
)
from aiobmsble._discovery import advertisement_matches
from aiobmsble._streamparser import StreamParser
from aiobmsble.basebms import BaseBMS
from aiobmsble.exceptions import BMSConfigError
from aiobmsble.plugin import BMSPrbDef, MatcherPattern, decode_problems
from aiobmsble.test_data import BMSAdvSample, bms_advertisements
from aiobmsble.utils import (
    BMSJSONEncoder,
    _load_bms_plugins,
    adv_dict_to_advdata,
    available_bms,
    get_bms_cls,
    identify,
    problem_levels,
)


@pytest.fixture(
    name="plugin",
    params=sorted(_load_bms_plugins(), key=lambda plugin: getattr(plugin, "__name__", "")),
    ids=lambda param: param.__name__.rpartition(".")[2],
)
def plugin_fixture(request: pytest.FixtureRequest) -> ModuleType:
    """Return module of a BMS."""
    assert isinstance(request.param, ModuleType)
    return request.param


async def test_identify(plugin: ModuleType) -> None:
    """Test that each BMS is correctly detected by a pattern.

    This also ensures that each BMS has at least one advertisement.
    """
    bms_type: str = getattr(plugin, "__name__", "").rsplit(".", 1)[-1]

    if bms_type == "dummy_bms":
        adv, address = (
            adv_dict_to_advdata({"local_name": "dummy"}),
            "cc:cc:cc:cc:cc:cc",
        )
    else:
        advertisements: tuple[BMSAdvSample, ...] = bms_advertisements(bms_type)
        assert advertisements, f"No advertisement provided for {bms_type} in test_data"
        adv, address, _type, _comments = advertisements[-1]

    bms_classes: list[type[BaseBMS]] = await identify(adv, address)
    assert bms_classes == [plugin.BMS]


@pytest.mark.parametrize(
    ("adv_dict", "msg"),
    [
        ({"platform_data": [123]}, "needs to be string"),
        ({"platform_data": ["00:11:22:aa:bb"]}, "only accepts MAC addresses"),
        ({"platform_data": ["00:11:22:aa:bb:zz"]}, "only accepts MAC addresses"),
        ({"platform_data": []}, "Invalid advertisement data"),
        ({"manufacturer_data": {"x": "00"}}, "Invalid advertisement data"),
    ],
    ids=["no_string", "short_mac", "no_hex_mac", "empty", "bad_manufacturer_id"],
)
def test_adv_dict_to_advdata_invalid(adv_dict: dict[str, Any], msg: str) -> None:
    """Check that malformed advertisement data raises BMSConfigError."""
    with pytest.raises(BMSConfigError, match=msg):
        adv_dict_to_advdata(adv_dict)


async def test_get_bms_cls(plugin: ModuleType) -> None:
    """Test that a BMS class is correctly returned from its name."""
    # strip _bms to get only type
    bms_type: str = getattr(plugin, "__name__", "").rsplit(".", 1)[-1]
    bms_class: type[BaseBMS] | None = await get_bms_cls(bms_type)
    assert bms_class == plugin.BMS


def test_available_bms_returns_classes() -> None:
    """Test that available_bms returns plugin classes rather than modules."""
    bms_classes: frozenset[type[BaseBMS]] = available_bms()
    assert bms_classes
    assert all(isinstance(bms_class, type) for bms_class in bms_classes)


@pytest.mark.parametrize("bms_type", ["unavailable_bms", "ignore_me"])
async def test_get_bms_cls_none(bms_type: str) -> None:
    """Test that a BMS class is None when name is not correct."""
    bms_class: type[BaseBMS] | None = await get_bms_cls(bms_type)
    assert bms_class is None


@pytest.mark.parametrize(
    "invalid_bms_class",
    [object(), object, None],
    ids=["not-a-type", "not-subclass", "missing"],
)
async def test_get_bms_cls_invalid_bms_class(
    monkeypatch: pytest.MonkeyPatch,
    invalid_bms_class: object,
) -> None:
    """Test that get_bms_cls returns None if module.BMS is missing or not a BaseBMS subclass."""
    test_module = ModuleType("aiobmsble.bms.invalid_bms")
    if invalid_bms_class is not None:
        monkeypatch.setattr(test_module, "BMS", invalid_bms_class, raising=False)

    def import_module(name: str) -> ModuleType:
        assert name == "aiobmsble.bms.invalid_bms"
        return test_module

    monkeypatch.setattr("aiobmsble.utils.importlib.import_module", import_module)

    assert await get_bms_cls("invalid_bms") is None


@pytest.mark.parametrize(
    ("modules"),
    [
        [  # Case 1: module name does not end with "_bms" -> skipped
            ("not_a_plugin", None),  # should be skipped by name
            ("valid_bms", "valid"),
        ],
        [  # Case 2: BMS is not subclass of BaseBMS -> skipped
            ("invalid_bms", "invalid"),  # wrong class
            ("valid_bms", "valid"),
        ],
    ],
    ids=["name-not-matching", "not-subclass"],
)
def test_load_bms_plugins_continue_paths(
    monkeypatch: pytest.MonkeyPatch,
    modules: list[tuple[str, str | None]],
) -> None:
    """Exercise continue paths in _load_bms_plugins."""

    def fake_iter_modules(_) -> Generator[tuple[None, str, None], Any, None]:
        for name, _ in modules:
            yield None, name, None

    fake_modules: dict[str, ModuleType] = {}

    for name, kind in modules:
        module = ModuleType(f"aiobmsble.bms.{name}")
        if kind is not None:
            bms_cls_type: type[BaseBMS | object] = {
                "valid": BaseBMS,
                "invalid": object,
            }.get(kind, object)

            bms = type("BMS", (bms_cls_type,), {})
            monkeypatch.setattr(module, "BMS", bms, raising=False)

        # if kind is None -> no BMS attribute needed (won't be imported)
        fake_modules[name] = module

    def fake_import(name: str) -> ModuleType:
        short_name: str = name.rpartition(".")[2]
        return fake_modules[short_name]

    monkeypatch.setattr("pkgutil.iter_modules", fake_iter_modules)
    monkeypatch.setattr("importlib.import_module", fake_import)

    result: frozenset[ModuleType] = _load_bms_plugins.__wrapped__()
    assert len(result) == 1

    # Ensure only valid modules are present
    for module in result:
        assert issubclass(module.BMS, BaseBMS)


async def test_identify_fail() -> None:
    """Test if identify returns an empty list if no BMS matches."""
    assert await identify(adv_dict_to_advdata({}), "") == []


@pytest.mark.parametrize(
    ("matcher", "adv_dict", "address", "expected"),
    [
        (  # Match service_uuid
            {"service_uuid": "1234"},
            {"service_uuids": ["1234"]},
            "",
            True,
        ),
        (  # Do not match service_uuid
            {"service_uuid": "abcd"},
            {"service_uuids": ["1234"]},
            "",
            False,
        ),
        (  # Match service_data_uuid
            {"service_data_uuid": "abcd"},
            {"service_data": {"abcd": b"\x01\x02"}},
            "",
            True,
        ),
        (  # Do not Match service_data_uuid
            {"service_data_uuid": "efgh"},
            {"service_data": {"abcd": b"\x01\x02"}},
            "",
            False,
        ),
        (  # Match manufacturer_id
            {"manufacturer_id": 123},
            {"manufacturer_data": {123: b"\x01\x02"}},
            "",
            True,
        ),
        (  # Do not match manufacturer_id
            {"manufacturer_id": 456},
            {"manufacturer_data": {123: b"\x01\x02"}},
            "",
            False,
        ),
        (  # Match manufacturer_data_start
            {"manufacturer_id": 123, "manufacturer_data_start": b"\x01"},
            {"manufacturer_data": {123: b"\x01\x02"}},
            "",
            True,
        ),
        (  # Do not match manufacturer_data_start
            {"manufacturer_id": 123, "manufacturer_data_start": b"\x02"},
            {"manufacturer_data": {123: b"\x01\x02"}},
            "",
            False,
        ),
        (  # Match local_name with wildcard
            {"local_name": "Test*"},
            {"local_name": "TestDevice"},
            "",
            True,
        ),
        (  # Do not match local_name with wildcard
            {"local_name": "Foo*"},
            {"local_name": "BarDevice"},
            "",
            False,
        ),
        (  # Multiple criteria: all must match
            {
                "service_uuid": "1234",
                "manufacturer_id": 123,
                "local_name": "Dev*",
            },
            {
                "service_uuids": ["1234"],
                "manufacturer_data": {123: b"\x01"},
                "local_name": "Device",
            },
            "",
            True,
        ),
        (
            {
                "service_uuid": "1234",
                "manufacturer_id": 999,
                "local_name": "Dev*",
            },
            {
                "service_uuids": ["1234"],
                "manufacturer_data": {123: b"\x01"},
                "local_name": "Device",
            },
            "",
            False,
        ),
        ({}, {}, "", True),  # Empty matcher matches always
        ({"oui": "00:11:22"}, {}, "00:11:22:aa:bb:cc", True),
        ({"oui": "AA:bb:CC"}, {}, "aa:BB:cc:00:11:22", True),
        ({"oui": "00:11:22-xx:yy:zz"}, {}, "00:11:22:aa:bb:cc", True),
        ({"oui": "00"}, {}, "00:11:22:aa:bb:cc", True),
    ],
    ids=[
        "service_uuid-match",
        "service_uuid-no-match",
        "service_data_uuid-match",
        "service_data_uuid-no-match",
        "manufacturer_id-match",
        "manufacturer_id-no-match",
        "manufacturer_data_start-match",
        "manufacturer_data_start-no-match",
        "local_name-wildcard-match",
        "local_name-wildcard-no-match",
        "multiple-criteria-all-match",
        "multiple-criteria-one-no-match",
        "empty-matcher-always-match",
        "OUI-matches",
        "OUI-match-case-insensitive",
        "OUI-matches-long",
        "OUI-matches-short",
    ],
)
def test_advertisement_matches(
    matcher: MatcherPattern, adv_dict: dict[str, Any], address: str, expected: bool
) -> None:
    """Test _advertisement_matches() returns the expected result for a given matcher/advertisement.

    Args:
        matcher: The matcher object or criteria used to evaluate the advertisement data.
        adv_dict: The advertisement data dictionary to be checked against the matcher.
        address: Bluetooth device address
        expected: The expected boolean result indicating if the advertisement matches the criteria.

    Asserts:
        That advertisement_matches(matcher, adv_data) returns the value specified by expected.

    """
    assert advertisement_matches(matcher, adv_dict_to_advdata(adv_dict), address) is expected


def test_single_complete_frame() -> None:
    """Test that a single complete frame is correctly parsed."""
    p = StreamParser()

    # Frame: DLE STX  <data>  DLE ETX
    data: Final[bytes] = bytes([p.STX, p.STX]) + b"ABC" + bytes([p.DLE, p.ETX])

    assert p.feed(data) == b"ABC"


def test_frame_split_across_chunks() -> None:
    """Test that a frame split across multiple chunks is correctly parsed."""
    p = StreamParser()

    chunk1: bytes = bytes([p.STX, p.STX]) + b"A"
    chunk2: bytes = b"BC" + bytes([p.DLE, p.ETX])

    assert p.feed(chunk1) is None
    assert p.feed(chunk2) == b"ABC"


def test_escaped_data_bytes() -> None:
    """Test that escaped special bytes within a frame are correctly handled."""
    p = StreamParser()

    # Inside a frame, DLE STX means literal STX byte
    data: Final[bytes] = (
        bytes([p.STX, p.STX])
        + bytes([p.DLE, p.STX])  # literal STX
        + bytes([p.DLE, p.DLE])  # literal DLE
        + bytes([p.DLE, p.ETX])  # end
    )

    assert p.feed(data) == bytes([p.STX, p.DLE])


def test_multiple_frames_in_one_stream() -> None:
    """Test that a stream with multiple frames is parsed, returning only the last frame."""
    p = StreamParser()

    stream: bytes = (
        bytes([p.STX, p.STX])
        + b"ONE"
        + bytes([p.DLE, p.ETX])
        + bytes([p.STX, p.STX])
        + b"TWO"
        + bytes([p.DLE, p.ETX])
    )

    # Only last frame is returned; earlier one is overwritten
    assert p.feed(stream) == b"TWO"


def test_incomplete_frame_returns_none() -> None:
    """Test that an incomplete frame returns None until it is completed."""
    p = StreamParser()

    data: Final[bytes] = bytes([p.STX, p.STX]) + b"HELLO"
    assert p.feed(data) is None


def test_escape_outside_frame_starts_frame() -> None:
    """Test that an escaped STX outside a frame starts a new frame."""
    p = StreamParser()

    # Outside frame: DLE sets escaped=True, next STX starts frame
    assert p.feed(bytes([p.DLE])) is None
    assert p.feed(bytes([p.STX])) is None  # frame started
    assert p.feed(b"A" + bytes([p.DLE, p.ETX])) == b"A"


def test_buffer_overflow_resets_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that if the buffer exceeds MAX_SIZE, the frame is reset and buffer cleared."""
    p = StreamParser()
    monkeypatch.setattr(StreamParser, "MAX_SIZE", 5)  # shrink for test

    data: Final[bytes] = bytes([p.STX, p.STX]) + b"123456"  # 6 bytes → overflow

    assert p.feed(data) is None
    # Parser should now be out of frame and buffer cleared
    assert p._in_frame is False
    assert p._buffer == bytearray()


def test_escape_then_non_special_inside_frame() -> None:
    """Test that an escape byte followed by a non-special byte inside a frame is handled correctly.

    (escape should be cleared, byte included)
    """
    p = StreamParser()

    p.feed(bytes([p.STX, p.STX]))  # Start frame

    # Escape then normal byte → escape cleared, byte ignored
    p.feed(bytes([p.DLE, ord("X")]))

    # End frame -> 'X' should NOT be included
    assert p.feed(bytes([p.DLE, p.ETX])) == b""


def test_escape_then_etx_closes_frame() -> None:
    """Test that escape byte followed by ETX ends the frame, excluding ETX from the data."""
    p = StreamParser()

    data: Final[bytes] = bytes([p.STX, p.STX]) + b"DATA" + bytes([p.DLE, p.ETX])

    assert p.feed(data) == b"DATA"


def test_problem_levels() -> None:
    """Check reduction of problems to the worst severity per problem type."""
    defs: Final[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(0x1, PrbType.CHARGE_OC, Severity.WARN),
        BMSPrbDef(0x2, PrbType.CHARGE_OC),
        BMSPrbDef(0x4, PrbType.FET_LOCKED),
    )
    assert problem_levels(decode_problems(0x7, defs)) == {
        PrbType.CHARGE_OC: Severity.PROTECT,
        PrbType.FET_LOCKED: Severity.INFO,
    }
    assert problem_levels([]) == {}


def test_json_encoder() -> None:
    """Check JSON encoding of a sample with all aiobmsble specific types."""
    sample: BMSSample = {
        "voltage": 13.2,
        "cell_voltages": [3.3, float("nan")],
        "temperatures": [TempSensor(25.5, TSKind.MOSFET), TempSensor(float("inf"))],
        "battery_mode": BMSMode.FLOAT,
        "battery_charging": True,
        "problems": [
            BMSProblem(PrbType.CELL_OV),
            BMSProblem(PrbType.OTHER, Severity.WARN, "x"),
        ],
        "packs": [{"voltage": 3.3, "temperatures": [TempSensor(1)]}],
    }
    encoded: str = json.dumps(sample, cls=BMSJSONEncoder, allow_nan=False)

    assert json.loads(encoded) == {
        "voltage": 13.2,
        "cell_voltages": [3.3, None],
        "temperatures": [
            {"value": 25.5, "kind": "mosfet"},
            {"value": None, "kind": "generic"},
        ],
        "battery_mode": "float",
        "battery_charging": True,
        "problems": [
            {"kind": "cell_ov", "level": "protect", "text": "Cell overvoltage"},
            {"kind": "other", "level": "warn", "text": "x"},
        ],
        "packs": [{"voltage": 3.3, "temperatures": [{"value": 1, "kind": "generic"}]}],
    }
    assert sample.get("temperatures", [])[0] == TempSensor(25.5, TSKind.MOSFET), "unchanged"


def test_json_encoder_limits() -> None:
    """Check JSON encoding of BMS limits."""
    limits: Final = {
        Limit.CELL_OVP: Threshold(trip=4.2, release=4.1),
        Limit.CHARGE_OTP: Threshold(trip=45, delay=2.5),
    }
    assert json.loads(json.dumps(limits, cls=BMSJSONEncoder)) == {
        "cell_ovp": {"trip": 4.2, "release": 4.1, "delay": None},
        "charge_otp": {"trip": 45, "release": None, "delay": 2.5},
    }
