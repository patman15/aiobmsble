"""Fixtures for the BMS plugin tests.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import Any, get_type_hints

import pytest

from aiobmsble import BMSSample
from aiobmsble.basebms import BaseBMS
from tests.test_basebms import is_instance_of_type


@pytest.fixture(autouse=True)
def check_sample_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify the value types of every sample returned by `update()` in plugin tests."""
    orig_update = BaseBMS.update
    hints: dict[str, Any] = get_type_hints(BMSSample)

    async def _checked_update(self: BaseBMS, *, raw: bool = False) -> BMSSample:
        result: BMSSample = await orig_update(self, raw=raw)
        for key, value in result.items():
            assert key in hints, f"Unexpected result key '{key}' not defined in BMSSample"
            assert is_instance_of_type(value, hints[key]), (
                f"{type(self).__name__}: {key} has wrong type {type(value).__name__}; "
                f"expected {hints[key]}"
            )
        name: str = type(self).__name__
        if "current" in result and "power" in result:
            current, power = result["current"], result["power"]
            assert current * power >= 0, (
                f"{name}: current ({current}) and power ({power}) have different signs"
            )
        if "current" in result and "battery_charging" in result and result["current"] < 0:
            assert result["battery_charging"] is False, (
                f"{name}: battery_charging must be False for negative current ({result['current']})"
            )
        return result

    monkeypatch.setattr(BaseBMS, "update", _checked_update)
