"""Test aiobmsble library via fuzzing.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import inspect
from types import ModuleType
from typing import TYPE_CHECKING, Final

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.service import BleakGATTService
from hypothesis import given, strategies as st
import pytest

from tests.bluetooth import generate_ble_device
from tests.conftest import MockBleakClient

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiobmsble.basebms import BaseBMS


@given(
    notifications=st.lists(st.binary(min_size=0, max_size=513), min_size=1, max_size=6)
)  # ATT is not allowed larger than 512 bytes
async def test_notification_handler(
    monkeypatch: pytest.MonkeyPatch,
    patch_bleak_client,
    pytestconfig: pytest.Config,
    plugin_fixture: ModuleType,
    notifications: list[bytes],
) -> None:
    """Test the notification handler."""

    # fuzzing can run from VScode (no coverage) or command line with option --no-cov
    if {"vscode_pytest"}.issubset(set(pytestconfig.invocation_params.args)) or (
        not pytestconfig.getoption("--no-cov")
    ):
        pytest.skip("Skipping fuzzing tests due to coverage generation!")

    async def patch_init() -> None:
        return

    patch_bleak_client(MockBleakClient)

    bms_instance: BaseBMS = plugin_fixture.BMS(  # char 10 needs to be A|B for OGT
        generate_ble_device(name="MockFuzz-BLE")
    )

    monkeypatch.setattr(
        bms_instance, "_init_connection", patch_init
    )  # required for _init_connection overloads, e.g. JK BMS

    await bms_instance._connect()
    notify_handler: Final[Callable[..., Awaitable[None] | None]] = (
        bms_instance._notification_handler
    )
    notify_characteristics: Final[BleakGATTCharacteristic] = BleakGATTCharacteristic(
        None, 1, "fff4", ["notify"], lambda: 512, BleakGATTService(None, 0, "fff0")
    )

    for data in notifications:
        if inspect.iscoroutinefunction(notify_handler):
            await notify_handler(notify_characteristics, bytearray(data))
        else:
            notify_handler(notify_characteristics, bytearray(data))

    await bms_instance.disconnect()
