"""Fixtures for the BMS plugin tests.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from typing import Any, get_type_hints

import pytest

from aiobmsble import BatterySample, BMSSample, PackSample
from aiobmsble.basebms import BaseBMS
from tests.test_basebms import is_instance_of_type


def _check_common(sample: BatterySample, label: str) -> None:
    """Check value consistency shared by the main sample and each pack."""
    current = sample.get("current")
    power = sample.get("power")
    if current is not None and power is not None:
        assert current * power >= 0, (
            f"{label}current ({current}) and power ({power}) have different signs"
        )
        voltage = sample.get("voltage")
        if voltage is not None:
            assert power == pytest.approx(voltage * current, abs=1.0), (
                f"{label}power ({power}) is inconsistent with "
                f"voltage ({voltage}) and current ({current})"
            )
    cell_count = sample.get("cell_count")
    cell_voltages = sample.get("cell_voltages")
    if cell_count is not None and cell_voltages is not None:
        assert cell_count == len(cell_voltages), (
            f"{label}cell_count ({cell_count}) does not match "
            f"the number of cell_voltages ({len(cell_voltages)})"
        )


def _check_bms(sample: BMSSample, label: str) -> None:
    """Check BMS-specific consistency (charging, balancing, cycles) of the main sample."""
    _check_common(sample, label)
    current = sample.get("current")
    battery_charging = sample.get("battery_charging")
    if current is not None and battery_charging is not None and current != 0:
        assert battery_charging is (current > 0), (
            f"{label}battery_charging ({battery_charging}) is inconsistent with current ({current})"
        )
    cell_count = sample.get("cell_count")
    balancing_cells = sample.get("balancing_cells")
    balancer = sample.get("balancer")
    if balancing_cells is not None and balancer is not None:
        assert balancer is (balancing_cells != 0), (
            f"{label}balancer ({balancer}) is inconsistent with balancing_cells ({balancing_cells})"
        )
    if balancing_cells is not None and cell_count is not None and 0 < cell_count < 32:
        assert balancing_cells & ~((1 << cell_count) - 1) == 0, (
            f"{label}balancing_cells ({balancing_cells}) references cells beyond "
            f"cell_count ({cell_count})"
        )
    cycles = sample.get("cycles")
    total_charge = sample.get("total_charge")
    design_capacity = sample.get("design_capacity")
    if cycles is not None and total_charge is not None and design_capacity:
        assert abs(cycles - total_charge // design_capacity) <= 1, (
            f"{label}cycles ({cycles}) is inconsistent with "
            f"total_charge ({total_charge}) / design_capacity ({design_capacity})"
        )


def _check_pack(pack: PackSample, label: str) -> None:
    """Check pack-specific consistency; packs currently share only the common checks."""
    _check_common(pack, label)


@pytest.fixture(autouse=True)
def check_sample_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify the value types and internal consistency of every sample returned by `update()`."""
    orig_update = BaseBMS.update
    hints: dict[str, Any] = get_type_hints(BMSSample)

    async def _checked_update(self: BaseBMS, *, raw: bool = False) -> BMSSample:
        result: BMSSample = await orig_update(self, raw=raw)
        name: str = type(self).__name__
        for key, value in result.items():
            assert key in hints, f"Unexpected result key '{key}' not defined in BMSSample"
            assert is_instance_of_type(value, hints[key]), (
                f"{name}: {key} has wrong type {type(value).__name__}; expected {hints[key]}"
            )
        _check_bms(result, f"{name}: ")
        for idx, pack in enumerate(result.get("packs", []), start=1):
            _check_pack(pack, f"{name}: Pack {idx}: ")
        if "pack_count" in result and "packs" in result:
            pack_count, packs = result["pack_count"], result["packs"]
            assert pack_count >= len(packs), (
                f"{name}: pack_count ({pack_count}) is smaller than "
                f"the number of packs ({len(packs)})"
            )
        return result

    monkeypatch.setattr(BaseBMS, "update", _checked_update)
