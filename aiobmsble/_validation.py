"""Private validation helpers.

Copyright (c) 2024-present Patrick Loschmidt
Project: aiobmsble, https://pypi.org/p/aiobmsble/
License: Apache-2.0, http://www.apache.org/licenses/
"""


def raise_if(
    condition: object,
    exception: type[Exception],
    message: str,
) -> None:
    """Raise an exception when a condition is not satisfied."""
    if not condition:
        raise exception(message)
