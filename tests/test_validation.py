"""Test private validation helpers.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""

import pytest

from aiobmsble._validation import ensure


def test_ensure() -> None:
    """Raise only when the supplied condition is false."""
    ensure(True, ValueError, "valid")

    with pytest.raises(ValueError, match="invalid"):
        ensure(False, ValueError, "invalid")
