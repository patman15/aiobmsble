"""Test private validation helpers."""

import pytest

from aiobmsble._validation import raise_if


def test_raise_if() -> None:
    """Raise only when the supplied condition is false."""
    raise_if(True, ValueError, "valid")

    with pytest.raises(ValueError, match="invalid"):
        raise_if(False, ValueError, "invalid")
