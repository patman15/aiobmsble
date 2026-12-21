"""Test the Eleksol battery BMS implementation.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

from aiobmsble.bms.eleksol_bms import BMS
from tests.test_basebms import BMSBasicTests


class TestBasicBMS(BMSBasicTests):
    """Test the basic BMS functionality."""

    bms_class = BMS


def test_characteristic_uuid() -> None:
    """Test that the characteristic UUIDs are correct and get coverage."""
    assert BMS._uuid_rx() == "ff07"
    assert BMS._uuid_tx() == "ff08"
