"""Test the BLE Battery Management System base class functions.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import asyncio
from collections.abc import Awaitable, Buffer, Callable
import inspect
import logging
from logging import DEBUG
from string import hexdigits
from types import UnionType
from typing import (
    Any,
    ClassVar,
    Final,
    Literal,
    NoReturn,
    cast,
    get_args,
    get_origin,
    get_type_hints,
    override,
)
from uuid import UUID

import aiooui
from bleak import BleakClient
from bleak.assigned_numbers import CharacteristicPropertyName
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.service import BleakGATTService, BleakGATTServiceCollection
from bleak.exc import BleakCharacteristicNotFoundError, BleakDeviceNotFoundError, BleakError
from bleak.uuids import normalize_uuid_str
from hypothesis import given, settings, strategies as st
import pytest

from aiobmsble import (
    PROBLEM_DEFAULTS,
    BMSConfig,
    BMSInfo,
    BMSLimits,
    BMSProblem,
    BMSSample,
    Limit,
    PackSample,
    PrbType,
    Severity,
    TempSensor,
    Threshold,
)
from aiobmsble.basebms import BaseBMS
from aiobmsble.bms.dummy_bms import BMS as DUMMYBMS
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
from aiobmsble.plugin import (
    BMSDp,
    BMSPackValue,
    BMSPrbDef,
    BMSValue,
    CellDp,
    GattDef,
    LimitDp,
    MatcherPattern,
    TempDp,
    b2str,
    crc8,
    crc_modbus,
    crc_sum,
    crc_xmodem,
    decode_problems,
    lrc_modbus,
    lstr2int,
)
from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient


class MockWriteModeBleakClient(MockBleakClient):
    """Emulate a BleakClient with selectable write mode response."""

    # The following attributes are used to simulate the behavior of the BleakClient
    # They need to be set via monkeypatching in the test since init() is called by the BMS
    PATTERN: list[bytes | Exception | None] = []  # data that is set to problem_code
    VALID_WRITE_MODES: list[CharacteristicPropertyName] = [
        "write-without-response",
        "write",
    ]
    EXP_WRITE_RESPONSE: list[bool] = []

    async def write_gatt_char(
        self,
        char_specifier: BleakGATTCharacteristic | int | str | UUID,
        data: Buffer,
        response: bool | None = None,
    ) -> None:
        """Issue write command to GATT."""
        await super().write_gatt_char(char_specifier, data, response)

        assert self._notify_callback is not None
        if self.PATTERN:
            # check if we have a pattern to return
            pattern: bytes | Exception | None = self.PATTERN.pop(0)
            exp_wr_mode: Final[bool] = self.EXP_WRITE_RESPONSE.pop(0)
            if isinstance(pattern, Exception):
                raise pattern

            req_wr_mode: Final[str] = "write" if response else "write-without-response"
            assert response == exp_wr_mode, "write response mismatch"

            if isinstance(pattern, bytes) and req_wr_mode in self.VALID_WRITE_MODES:
                # check if we have a dict to return
                self._notify_callback("rx_char", bytearray(pattern))
                return

            # if None was selected do not return (trigger timeout) and wait for next pattern
            return

        # no pattern left, raise exception
        raise ValueError


class MinTestBMS(BaseBMS):
    """Minimal Test BMS implementation."""

    INFO: ClassVar[BMSInfo] = {
        "manufacturer": "Test Manufacturer",
        "model": "minimal BMS for test",
    }
    GATT: ClassVar[GattDef] = GattDef(
        services=(normalize_uuid_str("afe0"),),
        rx="afe1",
        tx="afe2",
    )

    @override
    def _init_state(self) -> None:
        pass

    @staticmethod
    @override
    def _device_matchers() -> tuple[MatcherPattern, ...]:
        """Return the advertisement patterns used to identify the BMS."""
        return ({"local_name": "Test", "connectable": True},)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)
        # do not set event to make tests fail if await_notify is not set

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(b"mock_command", await_notify=False)  # do not wait
        return {"problem_code": 21}


class RawInfoTestBMS(MinTestBMS):
    """BMS exposing the plugin-specific device info hook for raw=True tests."""

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        return {"model_id": "override_model_id", "name": "override_name"}


class RxOnlyTestBMS(MinTestBMS):
    """Receive-only BMS without TX characteristic."""

    GATT: ClassVar[GattDef] = GattDef(services=(normalize_uuid_str("afe0"),), rx="afe1")


class DataTestBMS(MinTestBMS):
    """BMS providing simple data to test, e.g. value calculation."""

    @staticmethod
    @override
    def _raw_values() -> frozenset[BMSValue]:
        return frozenset({"battery_charging"})

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(b"mock_command", await_notify=False)  # do not wait
        return {
            "voltage": 13,
            "current": 1.7,
            "cycle_charge": 19,
            "cycles": 23,
            "problem_code": 21,
        }


class AliveTestBMS(MinTestBMS):
    """BMS exercising the periodic keep-alive task in the base class."""

    _ALIVE_INTERVAL: ClassVar[float | None] = 0.0

    @override
    def _init_state(self) -> None:
        self.alive_calls: int = 0
        self.alive_raise: bool = False

    @override
    async def _alive(self) -> None:
        """Record each periodic invocation, optionally failing the loop."""
        self.alive_calls += 1
        if self.alive_raise:
            msg = "keep-alive failure"
            raise RuntimeError(msg)


class OpGuardTestBMS(MinTestBMS):
    """BMS to verify that public operations do not overlap."""

    @override
    def _init_state(self) -> None:
        """Initialize the OpGuardTestBMS."""
        self._op_active = False

    @override
    async def _fetch_device_info(self) -> BMSInfo:
        if self._op_active:
            msg = "overlapping base operations"
            raise RuntimeError(msg)

        self._op_active = True
        try:
            await asyncio.sleep(0)
            await self._await_msg(b"mock_info", await_notify=False)
            return {"model_id": "mock_model_id"}
        finally:
            self._op_active = False

    @override
    async def _update(self) -> BMSSample:
        if self._op_active:
            msg = "overlapping base operations"
            raise RuntimeError(msg)

        self._op_active = True
        try:
            await asyncio.sleep(0)
            await self._await_msg(b"mock_update", await_notify=False)
            return {"problem_code": 21}
        finally:
            self._op_active = False

    @override
    async def _fetch_limits(self) -> BMSLimits:
        if self._op_active:
            msg = "overlapping base operations"
            raise RuntimeError(msg)

        self._op_active = True
        try:
            await asyncio.sleep(0)
            await self._await_msg(b"mock_limits", await_notify=False)
            return {Limit.CELL_OVP: Threshold(trip=3.65)}
        finally:
            self._op_active = False


class WMTestBMS(MinTestBMS):
    """Write mode mock BMS implementation."""

    _CHAR_TX_PROPERTIES: ClassVar[list[str]] = ["write"]

    @override
    def _init_state(self) -> None:
        self._char_tx_properties: list[str] = self._CHAR_TX_PROPERTIES

    @override
    def _wr_response(self, char: int | str) -> bool:
        return bool("write" in self._char_tx_properties)

    @override
    def _notification_handler(self, sender: BleakGATTCharacteristic, data: bytearray) -> None:
        """Handle the RX characteristics notify event (new data arrives)."""
        self._log.debug("RX BLE data: %s", data)
        self._data = data
        self._msg_event.set()

    @override
    async def _update(self) -> BMSSample:
        """Update battery status information."""
        await self._await_msg(b"mock_command")

        return {"problem_code": int.from_bytes(self._data, "big", signed=False)}


class BMSBasicTests:
    """Base class for BMS tests."""

    bms_class: ClassVar[type[BaseBMS]]
    config: BMSConfig = BMSConfig()

    def test_bms_descr(self) -> None:
        """Test that the BMS returns default information."""

        for key in ("manufacturer", "model"):
            assert str(self.bms_class.INFO.get(key, "")).strip()
        assert len(self.bms_class.bms_descr().strip())
        assert self.bms_class.bms_type().endswith("_bms")

    async def test_device_matchers(self) -> None:
        """Test that the BMS returns immutable BT matchers."""

        matchers = self.bms_class._device_matchers()
        assert isinstance(matchers, tuple)
        assert len(matchers)
        for matcher in matchers:
            if manufacturer_id := matcher.get("manufacturer_id"):
                assert manufacturer_id == manufacturer_id & 0xFFFF, f"incorrect {manufacturer_id=}"

            if service_uuid := matcher.get("service_uuid"):
                UUID(service_uuid)  # raises ValueError if malformed

            if manufacturer_data_start := matcher.get("manufacturer_data_start"):
                assert all(byte == byte & 0xFF for byte in manufacturer_data_start), (
                    "manufacturer_data_start needs to contain Byte values!"
                )

            if oui := matcher.get("oui"):
                parts: list[str] = oui.split(":")
                assert len(parts) == 3
                assert all(
                    len(part) == 2 and all(c in hexdigits for c in part) for part in parts
                ), f"incorrect {oui=}"
                await aiooui.async_load()
                if aiooui.get_vendor(oui) is None:
                    # OUI is not registered
                    assert (int(parts[0], 16) & 0xC0) not in (
                        0x00,  # Non-resolvable random private address
                        0x40,  # Resolvable random private address
                        # 0x80,  # 	Reserved for future use
                        # 0xC0,  # Static random device address
                    ), f"random private address OUI ({oui}) cannot be used for filtering!"

    def test_gatt(self) -> None:
        """Test that the BMS defines valid GATT service and characteristic UUIDs."""
        gatt: GattDef = self.bms_class.GATT

        assert isinstance(gatt.services, tuple)
        assert gatt.services
        for uuid in (*gatt.services, gatt.rx, gatt.tx or gatt.rx):
            UUID(normalize_uuid_str(uuid))  # raises ValueError if malformed

    async def test_empty_notification(self) -> None:
        """Verify that notification handler does not crash with empty input."""
        bms: BaseBMS = self.bms_class(generate_ble_device(), config=self.config)
        handler: Callable[..., Awaitable[None] | None] = bms._notification_handler
        char = BleakGATTCharacteristic(
            None, 1, "0001", ["notify"], lambda: 512, BleakGATTService(None, 0, "fff0")
        )
        try:
            if inspect.isawaitable(result := handler(char, b"")):
                await result
        except BufferError as exc:
            pytest.fail(f"{self.bms_class.__name__}: {exc!r}")
        finally:
            await bms.disconnect()

    async def test_result_value_types(
        self,
        patch_bleak_client: Callable[..., None],
        patch_bms_timeout: Callable[..., None],
        request: pytest.FixtureRequest,
    ) -> None:
        """Verify that update returns BMSSample fields with the correct types."""
        if "_update" not in self.bms_class.__dict__:
            pytest.skip(
                f"{self.bms_class.__name__} does not define _update(), skipping result type check."
            )

        module_vars: dict[str, object] = cast("dict[str, object]", vars(request.module))
        mock_client: type[BleakClient] = MockBleakClient

        for obj in module_vars.values():
            if (
                isinstance(obj, type)
                and issubclass(obj, MockBleakClient)
                and obj is not MockBleakClient
            ):
                mock_client = obj
                break

        patch_bms_timeout()
        patch_bleak_client(mock_client)

        bms: BaseBMS = self.bms_class(generate_ble_device(), config=self.config)
        result: BMSSample = await bms.update()
        await bms.disconnect()

        hints: dict[str, Any] = get_type_hints(BMSSample)
        assert isinstance(result, dict), "update must return a dict-like BMSSample"

        for key, value in result.items():
            assert key in hints, f"Unexpected result key '{key}' not defined in BMSSample"
            expected_type = hints[key]
            assert is_instance_of_type(value, expected_type), (
                f"{key} has wrong type {type(value).__name__}; expected {expected_type}"
            )


def _is_typed_dict(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, dict) and hasattr(tp, "__required_keys__")


def is_instance_of_type(value: Any, expected_type: Any) -> bool:
    """Check a value against a (TypedDict, union, list or plain) type annotation."""
    if expected_type is Any:
        return True

    result: bool

    if _is_typed_dict(expected_type):
        if not isinstance(value, dict):
            result = False
        else:
            entries = cast("dict[str, Any]", value)
            sub_hints: dict[str, Any] = get_type_hints(expected_type)
            required_keys: frozenset[str] = getattr(expected_type, "__required_keys__", frozenset())

            if (not required_keys.issubset(entries.keys())) or (
                not set(entries.keys()).issubset(sub_hints.keys())
            ):
                result = False
            else:
                result = all(
                    sub_key in sub_hints and is_instance_of_type(sub_value, sub_hints[sub_key])
                    for sub_key, sub_value in entries.items()
                )
    else:
        origin: Any = get_origin(expected_type)
        args: tuple[Any, ...] = get_args(expected_type)

        if origin is None:
            # int is valid for float (PEP 484 numeric tower), bool is not
            result = type(value) is expected_type or (expected_type is float and type(value) is int)
        elif origin is UnionType:
            result = any(is_instance_of_type(value, arg) for arg in args)
        elif type(value) is not origin:
            result = False
        elif origin is list:
            result = (not args) or all(is_instance_of_type(item, args[0]) for item in value)
        else:
            result = False

    return result


async def verify_device_info(
    patch_bleak_client: Callable[..., None],
    bleak_client: type[BleakClient],
    bms_class: type[BaseBMS],
    result_patch: dict[str, str] | None = None,
) -> None:
    """Test for subclasses. The BMS shall return device info from default characteristics."""
    if result_patch is None:
        result_patch = {}
    patch_bleak_client(bleak_client)
    bms: BaseBMS = bms_class(generate_ble_device())
    assert (
        await bms.device_info()
        == {
            "fw_version": "mock_FW_version",
            "hw_version": "mock_HW_version",
            "sw_version": "mock_SW_version",
            "manufacturer": "mock_manufacturer",
            "model": "mock_model",
            "serial_number": "mock_serial_number",
        }
        | result_patch
    )


@pytest.mark.parametrize(
    ("bt_patch", "result_patch"),
    [
        ({"2a28": b"mock_SW_version"}, {"sw_version": "mock_SW_version"}),
        ({"2a28": b""}, {}),
        ({}, {}),
    ],
    ids=["defaults", "empty", "no_char"],
)
async def test_device_info(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
    bt_patch: dict[str, bytes],
    result_patch: dict[str, str],
) -> None:
    """Verify that device_info reads BLE characteristic 180A and provides default values."""
    defaults: dict[str, bytes] = MockBleakClient.BT_INFO.copy()
    del defaults["2a28"]
    monkeypatch.setattr(MockBleakClient, "BT_INFO", defaults | bt_patch)
    patch_bleak_client()
    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    assert (
        await bms.device_info()
        == {
            "fw_version": "mock_FW_version",
            "model": "mock_model",
            "serial_number": "mock_serial_number",
            "hw_version": "mock_HW_version",
            "manufacturer": "mock_manufacturer",
        }
        | result_patch
    )


async def test_device_info_fail(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client: Callable[..., None]
) -> None:
    """Test only BMS default information is returned if characteristic 0x180a does not exit."""
    monkeypatch.setattr(BleakGATTServiceCollection, "get_service", lambda obj, char: None)
    patch_bleak_client()
    bms: MinTestBMS = MinTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=False))
    await bms.update()  # run update to have connection open
    assert await bms.device_info() == {
        "manufacturer": "Test Manufacturer",
        "model": "minimal BMS for test",
    }  # if characteristic does not exist, default values are returned
    assert bms.name == "MockBLEDevice"  # name is gathered from BLEDevice
    assert not bms._client.is_connected


async def test_device_info_raw_drops_defaults_only(patch_bleak_client: Callable[..., None]) -> None:
    """Verify that raw=True drops the static INFO defaults but still merges BLE/plugin data."""
    patch_bleak_client()
    bms: RawInfoTestBMS = RawInfoTestBMS(generate_ble_device())

    raw: BMSInfo = await bms.device_info(raw=True)
    # BLE service 0x180A is still queried and overwrites the absent INFO defaults
    assert raw == {
        "model": "mock_model",
        "serial_number": "mock_serial_number",
        "fw_version": "mock_FW_version",
        "hw_version": "mock_HW_version",
        "sw_version": "mock_SW_version",
        "manufacturer": "mock_manufacturer",
        "model_id": "override_model_id",
        "name": "override_name",
    }
    # static INFO defaults (e.g. "Test Manufacturer") are not present
    assert "Test Manufacturer" not in raw.values()
    assert "minimal BMS for test" not in raw.values()

    # without raw=True the same device reports static defaults merged with the same device data
    merged: BMSInfo = await bms.device_info()
    assert merged.get("model_id") == "override_model_id"
    assert merged.get("name") == "override_name"

    await bms.disconnect()


async def test_device_info_raw_skips_info_chars(patch_bleak_client: Callable[..., None]) -> None:
    """Verify that raw=True still honors _SKIP_INFO_CHARS: only plugin data is returned."""

    class SkipInfoTestBMS(RawInfoTestBMS):
        _SKIP_INFO_CHARS: ClassVar[bool] = True

    patch_bleak_client()
    bms: SkipInfoTestBMS = SkipInfoTestBMS(generate_ble_device())

    merged: BMSInfo = await bms.device_info()
    assert merged == {
        "manufacturer": "Test Manufacturer",
        "model": "minimal BMS for test",
        "model_id": "override_model_id",
        "name": "override_name",
    }

    raw: BMSInfo = await bms.device_info(raw=True)
    assert raw == {"model_id": "override_model_id", "name": "override_name"}

    await bms.disconnect()


@pytest.mark.parametrize("connected", [False, True], ids=["disconnected", "connected"])
async def test_limits_default(patch_bleak_client: Callable[..., None], connected: bool) -> None:
    """Verify that limits() defaults to empty and restores the connection state."""
    patch_bleak_client()
    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    if connected:
        await bms.update()  # run update to have connection open

    assert await bms.limits() == {}  # no limits available by default
    assert bms._client.is_connected is True

    await bms.disconnect()


def test_calc_pwr_charge_temp(bms_data_fixture: BMSSample) -> None:
    """Check if missing data is correctly calculated."""
    bms_data: BMSSample = bms_data_fixture
    ref: BMSSample = bms_data_fixture.copy()

    BaseBMS._add_missing_values(bms_data)
    ref = ref | {
        "cell_count": 2,
        "cycle_energy": 238,
        "delta_cell_voltage": 0.111,
        "power": (
            -91 if bms_data.get("current", 0) < 0 else 0 if bms_data.get("current") == 0 else 147
        ),
        # battery is charging if current is positive
        "battery_charging": bms_data.get("current", 0) > 0,
        "problem": False,
    }
    if bms_data.get("current", 0) < 0:
        ref |= {"runtime": 9415}

    assert bms_data == ref


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        (
            {"cell_voltages": [3.456, 3.567]},
            {
                "cell_count": 2,
                "delta_cell_voltage": 0.111,
                "voltage": 7.023,
                "problem": False,
            },
        ),
        (
            {"battery_level": 73, "design_capacity": 125},
            {"cycle_charge": 91.25, "problem": False},
        ),
        (
            {"cycle_charge": 421, "design_capacity": 983},
            {"battery_level": 42.8, "problem": False},
        ),
        (
            {"total_charge": 1234567, "design_capacity": 256},
            {"cycles": 4822, "problem": False},
        ),
        (
            {"current": -1.3, "cycle_charge": 73, "problem": False},
            {"battery_charging": False, "runtime": 202153, "problem": False},
        ),
        (
            {"current": 1.3, "cycle_charge": 73},
            {"battery_charging": True, "problem": False},
        ),
        ({}, {}),
    ],
    ids=[
        "voltage",
        "cycle_charge",
        "battery_level",
        "cycles",
        "runtime",
        "no_runtime",
        "no_data",
    ],
)
def test_calc_values(sample: BMSSample, expected: BMSSample) -> None:
    """Check if missing data is correctly calculated."""
    ref: BMSSample = sample.copy()
    BaseBMS._add_missing_values(sample)
    assert sample == ref | expected


@pytest.mark.parametrize(
    ("raw"),
    [True, False],
    ids=["raw", "ext"],
)
async def test_update(patch_bleak_client: Callable[..., None], raw: bool) -> None:
    """Check update function of the BMS returns values."""
    patch_bleak_client()
    bms: DataTestBMS = DataTestBMS(generate_ble_device())
    base_result: BMSSample = BMSSample(
        {
            "voltage": 13,
            "current": 1.7,
            "cycle_charge": 19,
            "cycles": 23,
            "problem_code": 21,
        }
    )
    if not raw:  # _raw_values() set to 'battery_charging'
        base_result.update(
            {
                "cycle_energy": 247,
                "power": 22.1,
                "problem": True,
            }
        )
    assert await bms.update(raw=raw) == base_result


class ProblemTestBMS(MinTestBMS):
    """BMS decoding its problem code."""

    _PROBLEMS: ClassVar[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(1 << 0, PrbType.CELL_OV),
        BMSPrbDef(1 << 2, PrbType.FET_LOCKED, Severity.INFO, text="locked by app"),
    )


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        (
            {"problem_code": 21},  # bits 0, 2, 4
            {
                "problems": [
                    BMSProblem(PrbType.CELL_OV, Severity.PROTECT, "Cell overvoltage"),
                    BMSProblem(PrbType.FET_LOCKED, Severity.INFO, "locked by app"),
                    BMSProblem(PrbType.UNKNOWN, Severity.WARN, "Unknown problem bit 4"),
                ],
                "problem": True,
            },
        ),
        (
            {"problem_code": 4},  # operating state notice only
            {
                "problems": [BMSProblem(PrbType.FET_LOCKED, Severity.INFO, "locked by app")],
                "problem": False,
            },
        ),
        ({"problem_code": 0}, {"problems": [], "problem": False}),
        ({"voltage": 13.0}, {"problem": False}),
    ],
    ids=["problems", "info_only", "no_problem", "no_problem_code"],
)
async def test_update_problems(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
    sample: BMSSample,
    expected: BMSSample,
) -> None:
    """Check that update decodes the problem code if the BMS defines _PROBLEMS."""

    async def _update(_self: BaseBMS) -> BMSSample:
        return sample.copy()

    monkeypatch.setattr(ProblemTestBMS, "_update", _update)
    patch_bleak_client()
    bms: ProblemTestBMS = ProblemTestBMS(generate_ble_device())
    assert await bms.update() == sample | expected
    assert "problems" not in await bms.update(raw=True)
    await bms.disconnect()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (0x00, []),
        (0x01, [PrbType.CELL_UV]),
        (0x02, [PrbType.CELL_OV]),
        (0x03, [PrbType.UNKNOWN]),  # value not defined, reported once
        (0x40, [PrbType.SHORT_CIRCUIT]),
        (0x50, [PrbType.SHORT_CIRCUIT]),  # any bit of mask
        (0x102, [PrbType.CELL_OV, PrbType.UNKNOWN]),
    ],
    ids=[
        "none",
        "field_low",
        "field_high",
        "field_undefined",
        "bit",
        "any_bit",
        "unknown",
    ],
)
def test_decode_problems(code: int, expected: list[PrbType]) -> None:
    """Check decoding of single bits, multi-bit fields, and undescribed bits."""
    defs: Final[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(0x03, PrbType.CELL_UV, value=0x01),
        BMSPrbDef(0x03, PrbType.CELL_OV, value=0x02),
        BMSPrbDef(0xF0, PrbType.SHORT_CIRCUIT, Severity.FAULT),
    )
    assert [p.kind for p in decode_problems(code, defs)] == expected


def test_decode_problems_value_zero() -> None:
    """Check exact zero matches are accepted for problem definitions."""
    defs: Final[tuple[BMSPrbDef, ...]] = (BMSPrbDef(0x3, PrbType.OTHER, value=0x0),)
    assert [p.kind for p in decode_problems(0x0, defs)] == [PrbType.OTHER]


def test_decode_problems_unknown_text() -> None:
    """Check that undefined field values and undescribed bits are reported distinctly."""
    defs: Final[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(0xFF00, PrbType.CELL_OV, value=0x0200),
        BMSPrbDef(0x0001, PrbType.SHORT_CIRCUIT),
    )
    assert decode_problems(0x1310, defs) == [
        BMSProblem(PrbType.UNKNOWN, Severity.WARN, "Unknown problem value 0x13"),
        BMSProblem(PrbType.UNKNOWN, Severity.WARN, "Unknown problem bit 4"),
    ]


def test_decode_problems_dedup_keeps_worst() -> None:
    """Check that problems with same kind and text are reported once with highest severity."""
    defs: Final[tuple[BMSPrbDef, ...]] = (
        BMSPrbDef(0x01, PrbType.CELL_UV, Severity.WARN, text="Cell undervoltage"),
        BMSPrbDef(0x02, PrbType.CELL_UV, Severity.PROTECT, text="Cell undervoltage"),
        BMSPrbDef(0x04, PrbType.CELL_UV, Severity.INFO, text="Cell undervoltage"),
        BMSPrbDef(0x08, PrbType.CELL_UV, Severity.PROTECT, text="Cell low"),
    )
    assert decode_problems(0x0F, defs) == [
        BMSProblem(PrbType.CELL_UV, Severity.PROTECT, "Cell undervoltage"),
        BMSProblem(PrbType.CELL_UV, Severity.PROTECT, "Cell low"),
    ]


def test_problem_str() -> None:
    """Check human readable representation of a problem."""
    problem: Final[BMSProblem] = decode_problems(
        0x1, (BMSPrbDef(0x1, PrbType.AFE_FAILURE, Severity.FAULT),)
    )[0]
    assert str(problem) == "Analog front-end (fault)"
    assert repr(problem) == "BMSProblem(AFE_FAILURE, FAULT, 'Analog front-end')"


def test_problem_defaults_complete() -> None:
    """Check that every problem type has a default severity and description."""
    assert set(PROBLEM_DEFAULTS) == set(PrbType)


def test_problem_defaults_applied() -> None:
    """Check that omitted level and text are taken from the kind's defaults."""
    assert BMSProblem(PrbType.AFE_FAILURE) == BMSProblem(
        PrbType.AFE_FAILURE, Severity.FAULT, "Analog front-end"
    )
    assert BMSProblem(PrbType.FET_LOCKED).level == Severity.INFO
    assert BMSProblem(PrbType.CELL_OV, Severity.WARN).text == "Cell overvoltage"
    assert BMSProblem(PrbType.OTHER, text="Wire resistance").level == Severity.WARN


async def test_op_guard_device_info_update(
    patch_bleak_client: Callable[..., None],
) -> None:
    """Verify device_info, limits, and update are serialized for one BMS instance."""
    patch_bleak_client()
    bms: OpGuardTestBMS = OpGuardTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=True))
    await bms._connect()

    info, limits, data = await asyncio.gather(bms.device_info(), bms.limits(), bms.update(raw=True))
    assert info == MockBleakClient.default_info | {"model_id": "mock_model_id"}
    assert limits == {Limit.CELL_OVP: Threshold(trip=3.65)}
    assert data == {"problem_code": 21}

    await bms.disconnect()


@pytest.mark.parametrize(
    ("problem_sample"),
    [
        ({"voltage": -1}, "negative overall voltage"),
        ({"cell_voltages": [5.907]}, "high cell voltage"),
        ({"cell_voltages": [-0.001]}, "negative cell voltage"),
        ({"delta_cell_voltage": 5.907}, "doubtful delta voltage"),
        ({"cycle_charge": 0}, "doubtful cycle charge"),
        ({"battery_level": 0}, "doubtful SoC"),
        ({"voltage": 0}, "zero overall voltage"),
        ({"cell_voltages": [0.0]}, "zero cell voltage"),
        ({"problem_code": 0x1}, "BMS problem code"),
        (
            {"problems": [BMSProblem(PrbType.LOW_SOC, Severity.WARN, "Low SoC")]},
            "decoded warning",
        ),
        (
            {"problems": [BMSProblem(PrbType.CELL_OV, Severity.PROTECT, "Cell overvoltage")]},
            "decoded protection",
        ),
        (
            {"problems": [BMSProblem(PrbType.AFE_FAILURE, Severity.FAULT, "Analog front-end")]},
            "decoded fault",
        ),
        ({"problem": True}, "BMS problem report"),
    ],
    ids=lambda param: param[1],
)
def test_problems(problem_sample: tuple[BMSSample, str]) -> None:
    """Check if missing data is correctly calculated."""
    bms_data: BMSSample = problem_sample[0].copy()

    BaseBMS._add_missing_values(bms_data)

    assert ("problem", True) in bms_data.items()


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        (
            {"cell_voltages": [3.4, 5.907]},
            [BMSProblem(PrbType.CELL_FAILURE, Severity.FAULT, "Cell voltage")],
        ),
        (
            {"voltage": -1},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.FAULT, "Overall voltage")],
        ),
        (
            {"delta_cell_voltage": 5.907},
            [BMSProblem(PrbType.CELL_FAILURE, Severity.FAULT, "Cell voltage delta")],
        ),
        (
            {"cycle_charge": 0},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.WARN, "Cycle charge")],
        ),
        (
            {"battery_level": 101},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.INFO, "Battery level")],
        ),
        (
            {
                "problems": [BMSProblem(PrbType.FET_LOCKED, Severity.INFO, "locked by app")],
                "voltage": -1,
            },
            [
                BMSProblem(PrbType.FET_LOCKED, Severity.INFO, "locked by app"),
                BMSProblem(PrbType.SENSOR_FAILURE, Severity.FAULT, "Overall voltage"),
            ],
        ),
        (
            {"current": float("nan")},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.FAULT, "Non-finite value")],
        ),
        (
            {"cell_voltages": [3.3, float("nan")]},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.FAULT, "Non-finite value")],
        ),
        (
            {"temperatures": [TempSensor(float("nan"))]},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.FAULT, "Non-finite value")],
        ),
        (
            {"cell_count": 4, "cell_voltages": [3.3, 3.3, 3.3]},
            [BMSProblem(PrbType.CELL_FAILURE, Severity.WARN, "Cell count")],
        ),
        (
            {"cell_count": 2, "cell_voltages": [3.3, 3.3, 3.3]},
            [BMSProblem(PrbType.CELL_FAILURE, Severity.WARN, "Cell count")],
        ),
        (
            {"delta_cell_voltage": -0.001},
            [BMSProblem(PrbType.CELL_FAILURE, Severity.FAULT, "Cell voltage delta")],
        ),
        (
            {"battery_health": 0},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.INFO, "Battery health")],
        ),
        (
            {"battery_health": 100.1},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.INFO, "Battery health")],
        ),
        (
            {"cycles": -1},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.WARN, "Negative absolute value")],
        ),
        (
            {"runtime": -1},
            [BMSProblem(PrbType.SENSOR_FAILURE, Severity.WARN, "Negative absolute value")],
        ),
        (
            {"packs": [{"cell_voltages": [3.3, 3.4]}, {"cell_voltages": [3.3, 6.0]}]},
            [BMSProblem(PrbType.CELL_FAILURE, Severity.FAULT, "Pack 2: Cell voltage")],
        ),
    ],
    ids=[
        "cell_voltage",
        "voltage",
        "delta_voltage",
        "cycle_charge",
        "battery_level",
        "info_kept",
        "nan_current",
        "nan_cell_voltage",
        "nan_temperatures",
        "missing_cell",
        "surplus_cell",
        "negative_delta_voltage",
        "zero_battery_health",
        "high_battery_health",
        "negative_cycles",
        "negative_runtime",
        "pack_cell_voltage",
    ],
)
def test_check_problems(sample: BMSSample, expected: list[BMSProblem]) -> None:
    """Check that failing sanity checks are added to the decoded problems."""
    bms_data: BMSSample = sample.copy()

    BaseBMS._add_missing_values(bms_data)

    assert bms_data.get("problems") == expected
    assert bms_data.get("problem") == any(p.level >= Severity.WARN for p in expected)


@pytest.mark.parametrize(
    ("sample"),
    [
        (
            {"problems": [BMSProblem(PrbType.FET_LOCKED, Severity.INFO, "locked by app")]},
            "info only",
        ),
        ({"problems": [], "problem_code": 0x1}, "decoded problems take precedence"),
        ({"voltage": 13.0, "cell_voltages": [3.4, 3.5]}, "valid values"),
    ],
    ids=lambda param: param[1],
)
def test_no_problems(sample: tuple[BMSSample, str]) -> None:
    """Check that operating state notices and valid values do not set a problem."""
    bms_data: BMSSample = sample[0].copy()

    BaseBMS._add_missing_values(bms_data)

    assert ("problem", False) in bms_data.items()


def test_check_values_limits() -> None:
    """Check that values at the limits of the plausible range are not reported."""
    bms_data: BMSSample = {
        "voltage": 4 * BaseBMS._MAX_CELL_VOLT,
        "cell_count": 4,
        "cell_voltages": [BaseBMS._MAX_CELL_VOLT] * 4,
        "battery_health": 100,
        "cycles": 0,
        "runtime": 0,
        "packs": [{"voltage": 13.2, "battery_health": 100, "cycles": 0}],
    }

    BaseBMS._add_missing_values(bms_data)

    assert "problems" not in bms_data
    assert bms_data.get("problem") is False


@pytest.mark.parametrize(
    ("replies", "exp_wr_response", "exp_output"),
    [
        ([b"\x12"], [True], [0x12]),
        (
            [None] * 2 * (BaseBMS._MAX_RETRY),
            [True] * (BaseBMS._MAX_RETRY) + [False] * (BaseBMS._MAX_RETRY),
            [TimeoutError()],
        ),
        (
            [None] * (BaseBMS._MAX_RETRY - 1) + [b"\x13"],
            [True] * (BaseBMS._MAX_RETRY),
            [0x13],
        ),
        (
            [None] * (BaseBMS._MAX_RETRY) + [b"\x14"],
            [True] * (BaseBMS._MAX_RETRY) + [False],
            [0x14],
        ),
        (
            [BleakError()]
            + [None] * (BaseBMS._MAX_RETRY - 1)
            + [b"\x15"]
            + [None] * (BaseBMS._MAX_RETRY - 1)
            + [b"\x16"],
            [True] + [False] * BaseBMS._MAX_RETRY + [False] * BaseBMS._MAX_RETRY,
            [0x15, 0x16],
        ),
        (
            [BleakDeviceNotFoundError("mock_device")],
            [False],
            [BMSConnectionError("mock_device")],
        ),
        (
            [None] * (BaseBMS._MAX_RETRY - 1) + [ValueError()],
            [True] * (BaseBMS._MAX_RETRY),
            [ValueError()],
        ),
    ],
    ids=[
        "basic_test",
        "no_response",
        "retry_count-1",
        "retry_count",
        "mode_switch",
        "no-retry-exc",
        "unhandled_exc",
    ],
)
async def test_write_mode(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
    patch_bms_timeout: Callable[..., None],
    replies: list[bytearray | Exception | None],
    exp_wr_response: list[bool],
    exp_output: list[int | Exception],
    request: pytest.FixtureRequest,
) -> None:
    """Check if write mode selection works correctly."""

    assert len(replies) == len(exp_wr_response), (
        "Replies and expected responses must match in length!"
    )
    patch_bms_timeout()
    monkeypatch.setattr(MockWriteModeBleakClient, "PATTERN", replies)
    monkeypatch.setattr(MockWriteModeBleakClient, "EXP_WRITE_RESPONSE", exp_wr_response)
    monkeypatch.setattr(
        WMTestBMS, "_CHAR_TX_PROPERTIES", ["write-no-response", "write"], raising=False
    )

    patch_bleak_client(MockWriteModeBleakClient)

    bms = WMTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=False))

    # NOTE: output must reflect the end result after one call, as init of HA resets the whole BMS!
    for output in exp_output:
        if isinstance(output, Exception):
            with pytest.raises(type(output)):
                await bms.update()
        else:
            assert await bms.update() == {
                "problem": (output != 0),
                "problem_code": output,
            }, f"{request.node.name} failed!"


async def test_wr_mode_reset(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client: Callable[..., None]
) -> None:
    """Check that write mode selection is reset on disconnect of the BMS."""
    monkeypatch.setattr(MockWriteModeBleakClient, "PATTERN", [b"\x42"])
    monkeypatch.setattr(MockWriteModeBleakClient, "EXP_WRITE_RESPONSE", [False])
    monkeypatch.setattr(WMTestBMS, "_CHAR_TX_PROPERTIES", ["write_without"], raising=False)
    patch_bleak_client(MockWriteModeBleakClient)

    bms: WMTestBMS = WMTestBMS(generate_ble_device())
    assert await bms.update() == {"problem": True, "problem_code": 0x42}
    assert bms._inv_wr_mode is False
    await bms.disconnect(reset=True)
    assert bms._inv_wr_mode is None


@pytest.mark.parametrize(
    "disconnect_error",
    [
        BleakError("mock BLE error"),
        TimeoutError("mock timeout"),
        EOFError("mock EOF"),
        ConnectionError("mock connection error"),
    ],
    ids=["bleak-error", "timeout", "eof", "connection-error"],
)
async def test_disconnect_hook_error(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
    disconnect_error: Exception,
) -> None:
    """Verify disconnect hook failures are logged and the BLE client is disconnected."""
    patch_bleak_client()
    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    await bms.update()

    async def fail_disconnect_hook() -> None:
        raise disconnect_error

    monkeypatch.setattr(bms, "_disconnect", fail_disconnect_hook)

    with caplog.at_level(DEBUG):
        await bms.disconnect()

    assert not bms.is_connected
    assert f"disconnect hook failed! ({type(disconnect_error).__name__})" in caplog.text


def test_get_bms_module() -> None:
    """Check that basebms and dummy_bms return correct module name."""
    assert BaseBMS.__module__ == "aiobmsble.basebms"
    assert DUMMYBMS.__module__ == "aiobmsble.bms.dummy_bms"


def test_abstract_notification_handler() -> None:
    """Check that the unimplemented notification handler stub raises."""
    handler: Callable[..., Any] = BaseBMS._notification_handler
    with pytest.raises(NotImplementedError):
        handler(object(), cast("BleakGATTCharacteristic", None), bytearray())


def test_log_prefix_name_not_format_string(
    patch_bleak_client: Callable[..., None], caplog: pytest.LogCaptureFixture
) -> None:
    """Check that format directives in the device name are logged literally."""
    patch_bleak_client(MockBleakClient)

    with caplog.at_level(DEBUG):
        MinTestBMS(generate_ble_device(name="Mock%s%5sBMS"))
    assert "Mock%s%5sBMS|5566: " in caplog.text
    assert "initializing" in caplog.text


def test_custom_logger(patch_bleak_client: Callable[..., None]) -> None:
    """Check that a caller-provided logger is used by the BMS."""
    patch_bleak_client(MockBleakClient)
    custom_logger: logging.Logger = logging.getLogger("custom-aiobmsble")

    bms = MinTestBMS(generate_ble_device(), logger=custom_logger)

    assert bms._log.logger is custom_logger


async def test_no_notify(
    patch_bleak_client: Callable[..., None], caplog: pytest.LogCaptureFixture
) -> None:
    """Test BMS update without waiting for notification event."""
    patch_bleak_client(MockBleakClient)

    bms: MinTestBMS = MinTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=False))
    with caplog.at_level(DEBUG):
        result: BMSSample = await bms.update()
    assert "MockBleakClient write_gatt_char afe2, data: b'mock_command'" in caplog.text
    assert result == {"problem": True, "problem_code": 21}
    assert not bms._client.is_connected


async def test_receive_only_no_tx(patch_bleak_client: Callable[..., None]) -> None:
    """Check that sending without explicit characteristic fails if the BMS has no TX."""
    patch_bleak_client(MockBleakClient)

    bms: RxOnlyTestBMS = RxOnlyTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=False))
    assert bms.GATT.tx is None
    with pytest.raises(NotImplementedError, match="receive-only"):
        await bms.update()


def test_gatt_required(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check that a BMS class without GATT definition is rejected."""
    monkeypatch.setattr(MinTestBMS, "GATT", None)

    with pytest.raises(TypeError, match="GATT"):
        MinTestBMS(generate_ble_device())


async def test_init_connect_fail(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Check that exceptions in connect function for guarding disconnect are ignored."""

    async def _raise_value_error(*args: Any) -> NoReturn:
        msg = "MockValueError"
        raise ValueError(msg)

    patch_bleak_client(MockBleakClient)
    monkeypatch.setattr(MinTestBMS, "_init_connection", _raise_value_error)

    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    with (
        caplog.at_level(DEBUG),
        pytest.raises(BMSDataError, match="BMS data incomplete") as exc_info,
    ):
        await bms.update()
    assert isinstance(exc_info.value.__cause__, ValueError)
    assert exc_info.value.bms_type == MinTestBMS.bms_type()
    assert exc_info.value.address == bms._ble_device.address


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (KeyError("k"), BMSDataError),
        (IndexError(), BMSDataError),
        (OverflowError(), BMSDataError),
        (TimeoutError(), BMSTimeoutError),
        (BleakCharacteristicNotFoundError("afe1"), BMSUnsupportedError),
        (BleakError("link lost"), BMSConnectionError),
        (EOFError(), BMSConnectionError),
        (BMSDataError(), BMSDataError),
        (BMSTimeoutError(), BMSTimeoutError),
        (BMSAuthError(), BMSAuthError),
        (BMSCommandRejectedError(), BMSCommandRejectedError),
    ],
    ids=[
        "key",
        "index",
        "overflow",
        "timeout",
        "char_not_found",
        "bleak",
        "eof",
        "bms_data",
        "bms_timeout",
        "bms_auth",
        "bms_cmd_rejected",
    ],
)
@pytest.mark.parametrize("keep_alive", [True, False], ids=["keep_alive", "disconnect"])
async def test_update_error_translation(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
    exc: Exception,
    expected: type[BMSError],
    keep_alive: bool,
) -> None:
    """Check that update errors become BMSError with device context and a message."""

    async def _raise(*_args: Any) -> NoReturn:
        raise exc

    patch_bleak_client(MockBleakClient)
    monkeypatch.setattr(MinTestBMS, "_update", _raise)

    bms: MinTestBMS = MinTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=keep_alive))
    with pytest.raises(expected) as exc_info:
        await bms.update()
    assert str(exc_info.value)
    assert exc_info.value.bms_type == MinTestBMS.bms_type()
    assert exc_info.value.address == bms._ble_device.address
    assert bms.is_connected is keep_alive
    await bms.disconnect()


async def test_context_mgr_connect_fail(
    monkeypatch: pytest.MonkeyPatch, patch_bleak_client: Callable[..., None]
) -> None:
    """Check that a failed connect in the context manager raises BMSConnectionError."""

    async def _raise(*_args: Any) -> NoReturn:
        msg = "no adapter"
        raise BleakError(msg)

    patch_bleak_client(MockBleakClient)
    monkeypatch.setattr(MinTestBMS, "_init_connection", _raise)

    bms: MinTestBMS = MinTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=True))
    with pytest.raises(BMSConnectionError, match="no adapter") as exc_info:
        async with bms:
            pytest.fail("context body must not run")
    assert isinstance(exc_info.value.__cause__, BleakError)
    assert exc_info.value.retryable
    assert not bms.is_connected


async def test_disconnect_never_raises(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Check that failures of subclass cleanup and stale-connection closing are only logged."""

    async def _raise(*_args: Any, **_kwargs: Any) -> NoReturn:
        msg = "mock failure"
        raise BleakError(msg)

    patch_bleak_client(MockBleakClient)
    monkeypatch.setattr(MinTestBMS, "_disconnect", _raise)
    monkeypatch.setattr("aiobmsble.basebms.close_stale_connections", _raise)

    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    await bms._connect()
    monkeypatch.setattr(bms, "_inv_wr_mode", True)
    await bms.disconnect(reset=True)

    assert not bms.is_connected
    assert bms._inv_wr_mode is None
    assert "disconnect hook failed! (BleakError)" in caplog.text
    assert "failed to close stale BMS connections (BleakError)" in caplog.text


async def test_context_mgr(
    patch_bleak_client: Callable[..., None],
) -> None:
    """Test that context manager provides data."""
    patch_bleak_client(MockBleakClient)

    async with DataTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=True)) as bms:
        assert await bms.update() == {
            "voltage": 13,
            "current": 1.7,
            "power": 22.1,
            "cycle_energy": 247,
            "cycle_charge": 19,
            "cycles": 23,
            "problem": True,
            "problem_code": 21,
        }
        assert bms.is_connected


async def test_context_mgr_fail(
    patch_bleak_client: Callable[..., None],
) -> None:
    """Check that context manager enforces `keep_alive=True`."""

    patch_bleak_client(MockBleakClient)

    with pytest.raises(ValueError, match=r"usage of context manager*"):
        async with MinTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=False)) as bms:
            await bms.update()


def test_cmd_modbus() -> None:
    """Test Modbus command building."""
    assert (
        BaseBMS._cmd_modbus(dev_id=0x01, fct=0x04, addr=0xAFFE, count=0x1234)
        == b"\x01\x04\xaf\xfe\x12\x34\xbd\x99"
    )


def test_crc_calculations() -> None:
    """Check if CRC calculations are correct."""
    # Example data for CRC calculation
    data: bytearray = bytearray([0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39])
    test_fn: list[tuple[Callable[[bytearray], int], int]] = [
        (crc_modbus, 0x4B37),
        (crc8, 0xA1),
        (crc_xmodem, 0x31C3),
        (lrc_modbus, 0xFE23),
        (crc_sum, 0xDD),
    ]

    for crc_fn, expected_crc in test_fn:
        calculated_crc: int = crc_fn(data)
        assert calculated_crc == expected_crc, f"Expected {expected_crc}, got {calculated_crc}"


def _ref_crc_modbus(data: bytes) -> int:
    crc: int = 0xFFFF
    for i in data:
        crc ^= i & 0xFF
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc % 2 else (crc >> 1)
    return crc & 0xFFFF


def _ref_crc_xmodem(data: bytes) -> int:
    crc: int = 0x0000
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (crc << 1) ^ 0x1021 if (crc & 0x8000) else (crc << 1)
    return crc & 0xFFFF


def _ref_crc8(data: bytes) -> int:
    crc: int = 0x00
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8C if crc & 0x1 else crc >> 1
    return crc & 0xFF


@given(data=st.binary(max_size=256))
@settings(max_examples=10)
def test_crc_library(data: bytes) -> None:
    """Verify the CRC library against the internal reference implementations."""
    assert crc_modbus(data) == _ref_crc_modbus(data)
    assert crc_xmodem(data) == _ref_crc_xmodem(data)
    assert crc8(data) == _ref_crc8(data)
    assert crc_modbus(bytearray(data)) == _ref_crc_modbus(data)


@pytest.mark.parametrize(
    ("data", "cells", "start", "size", "byteorder", "divider", "expected"),
    [
        # Two cells, big endian, default divider
        (b"\x0d\x80\x0d\xf7", 2, 0, 2, "big", 1000, [3.456, 3.575]),
        # Two cells, little endian, default divider
        (b"\x80\x0d\xf7\x0d", 2, 0, 2, "little", 1000, [3.456, 3.575]),
        # One cell, big endian, custom divider
        (b"\x30\x34", 1, 0, 2, "big", 10000, [1.234]),
        # Three cells, big endian, offset start
        (
            b"\x00\x00\x0d\x80\x0d\xf7\x0d\xa7",
            3,
            2,
            2,
            "big",
            1000,
            [3.456, 3.575, 3.495],
        ),
        # Not enough data for all cells
        (b"\x0d\x80", 2, 0, 2, "big", 1000, [3.456]),
        # Zero cells
        (b"\x0d\x80", 0, 0, 2, "big", 1000, []),
        # Divider = 1 (raw values)
        (b"\x01\x02\x03\x04", 2, 0, 2, "big", 1, [258, 772]),
    ],
    ids=[
        "two_cells_big_endian",
        "two_cells_little_endian",
        "one_cell_custom_divider",
        "three_cells_offset_start",
        "not_enough_data",
        "zero_cells",
        "divider_one_raw_values",
    ],
)
def test_decode_cells(
    data: bytes,
    cells: int,
    start: int,
    size: int,
    byteorder: Literal["little", "big"],
    divider: int,
    expected: list[float],
) -> None:
    """Test the _decode_cells method of BaseBMS with various input parameters."""
    result: list[float] = BaseBMS._decode_cells(
        data,
        CellDp(
            start=start,
            values=cells,
            size=size,
            byteorder=byteorder,
            divider=divider,
        ),
    )
    assert result == expected


@pytest.mark.parametrize(
    (
        "data",
        "values",
        "start",
        "size",
        "byteorder",
        "signed",
        "offset",
        "divider",
        "expected",
    ),
    [
        # Two signed big endian values, no offset, divider=1
        (b"\xff\xec\x00\x64", 2, 0, 2, "big", True, 0, 1, [-20, 100]),
        # Two unsigned little endian values, offset=0, divider=10
        (b"\x10\x00\x20\x00", 2, 0, 2, "little", False, 0, 10, [1.6, 3.2]),
        # One signed big endian value, offset=273.15, divider=1
        (b"\x0b\x98", 1, 0, 2, "big", False, 2731, 10, [23.7]),
        # Three signed little endian values, offset=0, divider=100
        (
            b"\x64\x00\xc8\xff\x2c\x01",
            3,
            0,
            2,
            "little",
            True,
            0,
            100,
            [1.0, -0.56, 3.0],
        ),
        # Not enough data for all values
        (b"\x00\x7d", 2, 0, 2, "big", True, 0, 1, (125,)),
        # Zero values requested
        (b"\x00\x7d", 0, 0, 2, "big", True, 0, 1, ()),
        # Divider = 1, offset = 7
        (b"\x00\x14", 1, 0, 2, "big", True, 7, 1, (13,)),
        # no offset, div = 10
        (b"\x65\x64\x00\x40", 4, 0, 1, "big", True, 0, 10, (10.1, 10.0, 0.0, 6.4)),
        # offset -40, div = 10
        (b"\x65\x64\x00\x40", 4, 0, 1, "big", True, 40, 10, (6.1, 6.0, 2.4)),
        # offset -25, div = 1
        (b"\x65\x64\x00\x40", 4, 0, 1, "big", True, 25, 1, (76, 75, 39)),
    ],
    ids=[
        "two_signed_big_endian",
        "two_unsigned_little_endian_div10",
        "one_signed_big_endian_kelvin_offset",
        "three_signed_little_endian_div100",
        "not_enough_data",
        "zero_values",
        "divider1_offset10",
        "no offset",
        "offset-40",
        "div-1",
    ],
)
def test_decode_temp(
    data: bytes,
    values: int,
    start: int,
    size: int,
    byteorder: Literal["little", "big"],
    signed: bool,
    offset: float,
    divider: int,
    expected: tuple[float, ...],
) -> None:
    """Test the _decode_temp method of BaseBMS with various input parameters."""
    result: list[TempSensor] = BaseBMS._decode_temp(
        data,
        TempDp(
            start=start,
            values=values,
            size=size,
            byteorder=byteorder,
            signed=signed,
            offset=offset,
            divider=divider,
        ),
    )
    assert result == [TempSensor(v) for v in expected]


@pytest.mark.parametrize(
    ("fields", "data", "byteorder", "start", "expected"),
    [
        (  # Test with big endian and multiple data points
            (
                BMSDp("voltage", 0, size=2, signed=False),
                BMSDp("current", 2, size=2, signed=True),
            ),
            b"\x0d\x80\xff\xec",
            "big",
            0,
            {"voltage": 3456.0, "current": -20},
        ),
        (  # Test with dict data, little endian
            (BMSDp("voltage", 0, size=2, signed=False, fct=lambda x: x / 10, idx=1),),
            {1: b"\x64\x00"},
            "little",
            0,
            {"voltage": 10},
        ),
        (  # Test with missing dict data
            (BMSDp("voltage", 0, size=2, signed=False, idx=2),),
            {1: b"\x64\x00"},
            "little",
            0,
            {},
        ),
        (  # Test with start
            (BMSDp("battery_level", 1, size=1, signed=False),),
            b"\x00\x7d",
            "big",
            0,
            {"battery_level": 125},
        ),
        (  # Test with start shifting the slice
            (BMSDp("voltage", 0, size=2, signed=False),),
            b"\x00\x00\x12\x34",
            "big",
            2,
            {"voltage": 0x1234},
        ),
    ],
    ids=[
        "be_multiple_dps",
        "le_dict_single_dp_lambda",
        "le_dict_missing_idx",
        "be_with_start",
        "be_start_shift_slice",
    ],
)
def test_decode_data(
    fields: tuple[BMSDp[BMSValue], ...],
    data: bytes | dict[int, bytes],
    byteorder: Literal["little", "big"],
    start: int,
    expected: BMSSample,
) -> None:
    """Test the _decode_data method of BaseBMS with various input parameters."""
    result: BMSSample = BaseBMS._decode_data(fields, data, byteorder=byteorder, start=start)
    assert result == expected


@pytest.mark.parametrize(
    ("fields", "data", "byteorder", "start", "expected"),
    [
        (
            (
                BMSDp("voltage", 0, size=2, signed=False),
                BMSDp("current", 2, size=2, signed=True),
                BMSDp("battery_level", -1, size=1, signed=False),
                BMSDp("cell_count", 3, size=2, signed=False),
            ),
            b"\x0d\x80\xff\xec",
            "big",
            0,
            {"voltage": 3456, "current": -20},
        ),
        (
            (
                BMSDp("voltage", 0, size=2, signed=False, fct=lambda value: value / 10),
                BMSDp("current", 2, size=1, signed=True),
            ),
            b"\xff\x64\x00\xec",
            "little",
            1,
            {"voltage": 10, "current": -20},
        ),
    ],
    ids=["big_endian_and_invalid_ranges", "little_endian_with_start_and_conversion"],
)
def test_decode_pack(
    fields: tuple[BMSDp[BMSPackValue], ...],
    data: bytes,
    byteorder: Literal["little", "big"],
    start: int,
    expected: PackSample,
) -> None:
    """Test the _decode_pack method of BaseBMS with various input parameters."""
    result: PackSample = BaseBMS._decode_pack(fields, data, byteorder=byteorder, start=start)
    assert result == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [(b"", ""), (b"\x00 ", ""), (b"test\x00 ", "test"), (b"test  \t\r ", "test")],
    ids=["empty", "hex", "text_hex", "test_space"],
)
def test_b2str(data: bytes, expected: str) -> None:
    """Test bytearray to string conversion function."""
    assert b2str(data) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("01", 1),
        ("01.1", 1),
        ("123", 123),
        ("0", 0),
        ("000", 0),
        ("123abc", 123),
        ("123.45", 123),
        ("1.2.3", 1),
        ("5", 5),
        ("999999", 999999),
    ],
    ids=[
        "leading_zero",
        "decimal_point",
        "three_digits",
        "zero",
        "multiple_zeros",
        "digits_then_letters",
        "digits_then_decimal",
        "digits_dot_digits_dot_digits",
        "single_digit",
        "large_number",
    ],
)
def test_lstr2int(data: str, expected: int) -> None:
    """Test string to integer conversion function."""
    assert lstr2int(data) == expected


# ---------------------------------------------------------------------------
# Connection timeout wrapper tests
# ---------------------------------------------------------------------------

TEST_TIMEOUT = 0.01  # very short timeout


async def test_connect_timeout_fires(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify hard timeout fires when establish_connection hangs."""

    async def _hang(**kwargs: Any) -> None:
        await asyncio.sleep(TEST_TIMEOUT * 10)

    patch_bleak_client()
    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    monkeypatch.setattr(bms, "_init_connection", _hang)
    monkeypatch.setattr(bms, "_CONNECT_TIMEOUT", TEST_TIMEOUT)

    with caplog.at_level(DEBUG), pytest.raises(TimeoutError):
        await bms.update()

    assert "failed to initialize BMS connection" in caplog.text


async def test_connect_within_timeout(
    patch_bleak_client: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify normal connection completes without timeout warning."""
    patch_bleak_client()
    bms: MinTestBMS = MinTestBMS(generate_ble_device())

    with caplog.at_level(DEBUG):
        await bms.update()

    assert "connection timed out" not in caplog.text
    assert bms._client.is_connected


async def test_connect_timeout_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
) -> None:
    """Verify cleanup disconnect is attempted when timeout fires."""
    disconnect_called: list[bool] = []

    async def _hang(**kwargs: Any) -> None:
        await asyncio.sleep(TEST_TIMEOUT * 10)

    original_disconnect = MockBleakClient.disconnect

    async def _tracking_disconnect(self: MockBleakClient) -> None:
        disconnect_called.append(True)
        await original_disconnect(self)

    patch_bleak_client()
    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    monkeypatch.setattr(bms, "_init_connection", _hang)
    monkeypatch.setattr(MockBleakClient, "disconnect", _tracking_disconnect)
    monkeypatch.setattr(bms, "_CONNECT_TIMEOUT", TEST_TIMEOUT)

    with pytest.raises(TimeoutError):
        await bms.update()

    # disconnect called at least once (stale cleanup + timeout cleanup)
    assert len(disconnect_called) >= 1


class MockGATTService:
    """Mock BLE GATT service for gatt_profile()."""

    def __init__(self, name: str, characteristics: list["MockGATTCharacteristic"]) -> None:
        """Initialize mock GATT service."""
        self._name: str = name
        self.characteristics: list[MockGATTCharacteristic] = characteristics

    def __str__(self) -> str:
        """Return mock service string."""
        return self._name


class MockGATTCharacteristic:
    """Mock BLE GATT characteristic for gatt_profile()."""

    def __init__(
        self,
        name: str,
        properties: list[str],
        descriptors: list["MockGATTDescriptor"],
    ) -> None:
        """Initialize mock GATT characteristic."""
        self._name: str = name
        self.properties: list[str] = properties
        self.descriptors: list[MockGATTDescriptor] = descriptors

    def __str__(self) -> str:
        """Return mock characteristic string."""
        return self._name


class MockGATTDescriptor:
    """Mock BLE GATT descriptor for gatt_profile()."""

    def __init__(self, name: str) -> None:
        """Initialize mock GATT descriptor."""
        self._name: str = name

    def __str__(self) -> str:
        """Return mock descriptor string."""
        return self._name


class MockGATTProfileBleakClient(MockBleakClient):
    """Mock BleakClient with a GATT profile."""

    @property
    def services(self) -> list[MockGATTService]:  # type: ignore[override]
        """Mock GATT services."""
        return [
            MockGATTService(
                "service_1",
                [
                    MockGATTCharacteristic(
                        "char_1_read",
                        ["read", "notify"],
                        [MockGATTDescriptor("descriptor_1")],
                    ),
                    MockGATTCharacteristic(
                        "char_2_write",
                        ["write"],
                        [MockGATTDescriptor("descriptor_2")],
                    ),
                ],
            ),
            MockGATTService(
                "service_2",
                [
                    MockGATTCharacteristic(
                        "char_3_notify",
                        ["notify"],
                        [MockGATTDescriptor("descriptor_3")],
                    ),
                ],
            ),
        ]


class MockEmptyGATTProfileBleakClient(MockBleakClient):
    """Mock BleakClient with a GATT profile."""

    @property
    def services(self) -> list[BleakGATTServiceCollection]:  # type: ignore[override]
        """Mock GATT services empty."""
        return []


async def test_get_gatt_profile(
    patch_bleak_client: Callable[..., None],
) -> None:
    """Verify gatt_profile returns one line for each service, characteristic and descriptor."""

    patch_bleak_client(MockGATTProfileBleakClient)

    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    await bms._client.connect()

    result: str = await bms.gatt_profile()

    assert result.splitlines() == [
        "SRV service_1",
        "  CHR char_1_read (read,notify)",
        "    DCR descriptor_1",
        "  CHR char_2_write (write)",
        "    DCR descriptor_2",
        "SRV service_2",
        "  CHR char_3_notify (notify)",
        "    DCR descriptor_3",
    ]


async def test_get_gatt_profile_not_connected(
    patch_bleak_client: Callable[..., None],
) -> None:
    """Verify gatt_profile returns error message when device not connected."""
    patch_bleak_client(MockBleakClient)
    bms: MinTestBMS = MinTestBMS(generate_ble_device())

    assert await bms.gatt_profile() == "device not connected"


async def test_get_gatt_profile_empty(
    patch_bleak_client: Callable[..., None],
) -> None:
    """Verify gatt_profile returns error message when device not connected."""
    patch_bleak_client(MockEmptyGATTProfileBleakClient)
    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    await bms._client.connect()

    assert await bms.gatt_profile() == "no services found"


async def test_get_gatt_profile_error(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client: Callable[..., None],
) -> None:
    """Verify gatt_profile returns error string when BleakError occurs."""
    patch_bleak_client(MockGATTProfileBleakClient)
    bms: MinTestBMS = MinTestBMS(generate_ble_device())
    await bms._client.connect()

    def raise_bleak_error(_self) -> NoReturn:
        msg = "mock error"
        raise BleakError(msg)

    # Monkeypatch services property to raise BleakError
    monkeypatch.setattr(MockGATTProfileBleakClient, "services", property(raise_bleak_error))

    assert "mock error" in await bms.gatt_profile()


async def test_alive_loop_running(
    patch_bleak_client: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify the periodic keep-alive loop invokes `_alive` and is cancelled on disconnect."""
    patch_bleak_client()
    bms: AliveTestBMS = AliveTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=True))

    await bms.update()
    connected: bool = bms.is_connected
    assert connected is True

    for _ in range(3):
        await asyncio.sleep(0)
    assert bms.alive_calls > 0

    with caplog.at_level(DEBUG):
        await bms.disconnect()
    assert bms.is_connected is False
    assert "task 'BMS keep-alive' was cancelled" in caplog.text


async def test_alive_loop_exception(
    patch_bleak_client: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify an exception in the keep-alive loop is logged via the done callback."""
    patch_bleak_client()
    bms: AliveTestBMS = AliveTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=True))
    bms.alive_raise = True

    with caplog.at_level(DEBUG):
        await bms.update()
        for _ in range(10):
            await asyncio.sleep(0)
            if "terminated unexpectedly" in caplog.text:
                break

    assert "task 'BMS keep-alive' terminated unexpectedly" in caplog.text
    await bms.disconnect()  # task already done -> no cancellation needed


async def test_alive_task_disabled(patch_bleak_client: Callable[..., None]) -> None:
    """Verify no keep-alive task is started when `_ALIVE_INTERVAL` is None."""
    patch_bleak_client()
    bms: MinTestBMS = MinTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=True))

    await bms.update()
    assert bms._alive_task is None
    await bms.disconnect()


async def test_alive_default_not_implemented() -> None:
    """Check that the default `_alive` implementation raises."""
    bms: Any = object()
    with pytest.raises(NotImplementedError):
        await BaseBMS._alive(bms)


async def test_reconnect_with_running_alive_task(
    patch_bleak_client: Callable[..., None],
) -> None:
    """Verify `_start_alive_task` skips creating a new task when one is running."""
    patch_bleak_client()

    bms: AliveTestBMS = AliveTestBMS(generate_ble_device(), config=BMSConfig(keep_alive=True))
    await bms.update()  # first update: keep-alive task created
    task: Final = bms._alive_task
    assert task is not None
    assert not task.done()

    await bms._client.disconnect()  # silent transport drop, task keeps running
    await bms.update()  # reconnect: running task is reused, not recreated
    assert bms._alive_task is task

    await bms.disconnect()  # cleanup cancels the task


def test_decode_limits() -> None:
    """Verify limit decoding for scaling, offset, signedness, and dropped values."""
    fields: tuple[LimitDp, ...] = (
        LimitDp(Limit.CELL_OVP, "trip", 0, scale=0.001),
        LimitDp(Limit.CELL_OVP, "release", 2, scale=0.001),
        LimitDp(Limit.CHARGE_OCP, "trip", 4, size=1, invalid=0xFF),
        LimitDp(Limit.CHARGE_OCP, "delay", 5, size=1),
        LimitDp(Limit.CHARGE_UTP, "trip", 6, size=1, signed=True),
        LimitDp(Limit.CHARGE_UTP, "release", 7, size=1, offset=20.0),
        LimitDp(Limit.CHARGE_OTP, "release", 7, size=1, offset=-1.0),
        LimitDp(Limit.FET_OTP, "trip", 8),  # beyond end of frame
        LimitDp(Limit.PACK_OVP, "trip", -1),  # invalid position
    )
    assert BaseBMS._decode_limits(
        fields, b"\x41\x0e\x3a\x0e\xff\x07\xec\x05", byteorder="little"
    ) == {
        Limit.CELL_OVP: Threshold(trip=3.649, release=3.642),
        Limit.CHARGE_UTP: Threshold(trip=-20.0, release=-15.0),
    }


class SecretTestBMS(MinTestBMS):
    """Minimal test BMS that accepts a secret."""

    ACCEPT_SECRET: ClassVar[bool] = True


@pytest.mark.parametrize(
    ("secret", "reason"),
    [
        ("non\u00e9", "ASCII"),
        ("x" * 256, "exceeds 255"),
    ],
    ids=["non_ascii", "too_long"],
)
async def test_invalid_secret_config_error(
    patch_bleak_client: Callable[..., None], secret: str, reason: str
) -> None:
    """Check that an unencodable secret raises a non-retryable BMSConfigError before connecting."""

    patch_bleak_client(MockBleakClient)
    bms = SecretTestBMS(generate_ble_device(), config=BMSConfig(secret=secret))

    with pytest.raises(BMSConfigError, match=reason) as exc_info:
        await bms.update()

    assert exc_info.value.retryable is False
    assert not bms._client.is_connected
    await bms.disconnect()


async def test_secret_max_length_accepted(patch_bleak_client: Callable[..., None]) -> None:
    """Check that a 255-byte ASCII secret passes validation."""

    patch_bleak_client(MockBleakClient)
    bms = SecretTestBMS(generate_ble_device(), config=BMSConfig(secret="x" * 255))

    bms._check_secret()  # must not raise
    await bms.disconnect()


async def test_secret_rejected_without_accept(patch_bleak_client: Callable[..., None]) -> None:
    """Check that a secret for a plugin without `ACCEPT_SECRET` raises a non-retryable error."""

    patch_bleak_client(MockBleakClient)
    bms = MinTestBMS(generate_ble_device(), config=BMSConfig(secret="1234"))

    with pytest.raises(BMSConfigError, match="does not accept a secret") as exc_info:
        await bms.update()

    assert exc_info.value.retryable is False
    assert not bms._client.is_connected
    await bms.disconnect()


async def test_no_secret_without_accept(patch_bleak_client: Callable[..., None]) -> None:
    """Check that an update without a secret succeeds for plugins without `ACCEPT_SECRET`."""

    patch_bleak_client(MockBleakClient)
    bms = MinTestBMS(generate_ble_device(), config=BMSConfig())

    result: BMSSample = await bms.update()  # must not raise
    assert result == {"problem_code": 21, "problem": True}
    await bms.disconnect()
