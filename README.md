[![GitHub Release][releases-shield]](https://pypi.org/p/aiobmsble/)
[![Python Version][python-shield]](https://python.org/)
[![License][license-shield]](LICENSE)

# Aiobmsble

Asynchronous library to query battery management systems (BMSs) via Bluetooth LE, built on [asyncio](https://docs.python.org/3/library/asyncio.html) and [Bleak](https://pypi.org/project/bleak/). It is developed to support the [BMS_BLE-HA integration](https://github.com/patman15/BMS_BLE-HA/) for Home Assistant, but it can be useful in any Python environment.

> [!CAUTION]
> This library **shall not be used for safety relevant operations**! The correctness or availability of data cannot be guaranteed (see [warranty section of the license](LICENSE)),
> since the implementation is mostly based on openly available information or non-validated vendor specifications.
> Further, issues with the Bluetooth connection, e.g. disturbances, can lead to unavailable or incorrect values.
>
> **Do not rely** on the values to control actions that prevent battery damage, overheating (fire), or similar.

* [Features](#features)
* [Installation](#installation)
* [Quick start](#quick-start)
* [Usage](#usage)
* [Supported devices](#supported-devices)
* [Documentation](#documentation)
* [Development](#development)
* [Troubleshooting](#troubleshooting)
* [Thanks to](#thanks-to)
* [References](#references)
* [License](#license)

## Features
- Autodetection of compatible BLE BMSs
- 50+ different protocol variants
- Automatic detection of the compatible BLE write mode
- Asynchronous operation using [asyncio](https://docs.python.org/3/library/asyncio.html)
- Query multiple batteries in parallel
- 100% test coverage plus fuzz tests for BLE data

## Installation
Requires Python 3.12+. Install Python and pip if you have not already, then run:
```bash
pip3 install pip --upgrade
pip3 install aiobmsble
```
This installs the latest library release and all of its Python dependencies.

## Quick start
The following example scans for devices, identifies the supported BMSs, and prints their data:

```python
import asyncio

from bleak import BleakScanner
from aiobmsble import BMSError, BMSSample
from aiobmsble.utils import identify


async def main() -> None:
    for device, adv in (await BleakScanner.discover(return_adv=True)).values():
        if not (bms_classes := await identify(adv, device.address)):
            continue
        try:
            async with bms_classes[0](ble_device=device) as bms:
                print(await bms.device_info())
                data: BMSSample = await bms.update()
                print(data)
        except BMSError as exc:
            print(f"{device.address}: query failed: {exc}")


asyncio.run(main())
```

If the BMS type is known, import its class directly, e.g. `from aiobmsble.bms.dummy_bms import BMS`.
For continuous polling, see the [quick start guide](docs/quickstart.md) and the [minimal example](examples/minimal.py).

## Usage

### Command line
To identify all devices that are reachable and supported by the library, run
```bash
aiobmsble
```
after [installation](#installation).

To identify the BMS type from JSON advertisement data, e.g. from the [Home Assistant  Advertisement Monitor](https://my.home-assistant.io/redirect/bluetooth_advertisement_monitor/?sort=rssi&direction=desc), run
```bash
aiobmsble --json '{"local_name": "dummy"}'
```

### Python API
To include the library in your own code, see the [quick start](https://patman15.github.io/aiobmsble/aiobmsble.html#quick-start) and the [API documentation](https://patman15.github.io/aiobmsble/).

### Exceptions
Public operations raise exceptions derived from `BMSError`. `retryable` distinguishes
temporary failures from configuration or authentication errors that require user action.
All exception classes are described in the [API documentation](https://patman15.github.io/aiobmsble/aiobmsble/exceptions.html).

```python
from aiobmsble import BMSAuthError, BMSConfigError, BMSError

try:
    data = await bms.update()
except BMSAuthError:
    ...  # ask for a new secret/PIN and stop polling until it is provided
except BMSConfigError:
    ...  # fix the application configuration
except BMSError as exc:
    if exc.retryable:
        ...  # mark the device unavailable and retry at the next poll interval
    else:
        ...  # wrong plugin or unsupported device, stop polling
```

### Using the recorded advertisements in integration tests
The library provides recorded advertisement data that you can use to verify that BMSs are detected:

```python
from aiobmsble.test_data import bms_advertisements


def test_advertisements() -> None:
    """Run some tests with the advertisements"""
    for advertisement, address, bms_type, _comments in bms_advertisements():
        ...
```

## Supported devices
The [list of supported devices](https://github.com/patman15/BMS_BLE-HA?tab=readme-ov-file#supported-devices) is maintained in the repository of the related [Home Assistant integration](https://github.com/patman15/BMS_BLE-HA).

For details about the data supported per BMS, see the [BMS data table](https://github.com/patman15/aiobmsble/blob/main/docs/available_bms_data.csv):

- A `✓` means that the field is directly available from the BMS.
- A `.` means that the field is not natively available, but all required fields for its calculation are available.
- Empty means that the field is not available at all.

## Documentation
The project uses [pdoc](https://pdoc.dev/) to generate the [API documentation](https://patman15.github.io/aiobmsble/).
To generate it locally, [install for development](#development) and run
```bash
pdoc -d google aiobmsble aiobmsble.basebms aiobmsble.exceptions aiobmsble.utils aiobmsble.plugin aiobmsble.test_data aiobmsble.bms -o docs/api
```
The output is written to `docs/api`, which is ignored by git.

## Development
Clone the repository and install the development dependencies:
```bash
git clone https://github.com/patman15/aiobmsble.git
cd aiobmsble
pip3 install -e ".[dev]"
prek install
```
`prek install` enables the automatic checks on each commit. Run `pytest`, `ruff check .`, `mypy .`, `codespell`, and `pyright` before opening a pull request.
See [CONTRIBUTING.md](CONTRIBUTING.md) for the contribution and plugin guidelines.

## Troubleshooting
If you have problems with the library, enable debug logging. Run `aiobmsble -v` to scan for reachable devices with debug logging.

### Reporting an issue
1. Record a debug log with `aiobmsble -v -l debug.log`.
2. **Before sharing the debug log publicly, review it for sensitive information and redact anything you do not want to disclose.** MAC addresses can be anonymized by masking the last three bytes, e.g. `AA:BB:CC:11:22:33` → `AA:BB:CC:00:00:00`.
3. [Open an issue](https://github.com/patman15/aiobmsble/issues/new?assignees=&labels=question&projects=&template=support.yml) with a good description of your question or problem, or [open a bug](https://github.com/patman15/aiobmsble/issues/new?assignees=&labels=Bug&projects=&template=bug.yml) if you think the library behaves incorrectly, including what happened and what you expected.
4. Attach `debug.log` **as a file** to the issue.

## Thanks to
Thanks to everyone who helped make the library better:

<details>
<summary>Show all contributors</summary>

[@gkathan](https://github.com/patman15/BMS_BLE-HA/issues/2),
[@downset](https://github.com/patman15/BMS_BLE-HA/issues/19),
[@gerritb](https://github.com/patman15/BMS_BLE-HA/issues/22),
[@Goaheadz](https://github.com/patman15/BMS_BLE-HA/issues/24),
[@alros100, @majonessyltetoy](https://github.com/patman15/BMS_BLE-HA/issues/52),
[@snipah, @Gruni22](https://github.com/patman15/BMS_BLE-HA/issues/59),
[@azisto](https://github.com/patman15/BMS_BLE-HA/issues/78),
[@BikeAtor, @Karatzie](https://github.com/patman15/BMS_BLE-HA/issues/57),
[@PG248](https://github.com/patman15/BMS_BLE-HA/issues/85),
[@SkeLLLa, @romanshypovskyi](https://github.com/patman15/BMS_BLE-HA/issues/90),
[@riogrande75, @ebagnoli, @andreas-bulling](https://github.com/patman15/BMS_BLE-HA/issues/101),
[@goblinmaks, @andreitoma-github](https://github.com/patman15/BMS_BLE-HA/issues/102),
[@hacsler](https://github.com/patman15/BMS_BLE-HA/issues/103),
[@ViPeR5000](https://github.com/patman15/BMS_BLE-HA/pull/182),
[@edelstahlratte](https://github.com/patman15/BMS_BLE-HA/issues/161),
[@nezra](https://github.com/patman15/BMS_BLE-HA/issues/164),
[@Fandu21](https://github.com/patman15/BMS_BLE-HA/issues/194),
[@rubenclark74](https://github.com/patman15/BMS_BLE-HA/issues/186),
[@geierwally1978](https://github.com/patman15/BMS_BLE-HA/issues/240),
[@Tulexcorp](https://github.com/patman15/BMS_BLE-HA/issues/271),
[@oliviercommelarbre](https://github.com/patman15/BMS_BLE-HA/issues/279),
[@shaf](https://github.com/patman15/BMS_BLE-HA/issues/286),
[@gavrilov](https://github.com/patman15/BMS_BLE-HA/issues/247),
[@SOLAR-RAIDER](https://github.com/patman15/BMS_BLE-HA/issues/291),
[@prodisz](https://github.com/patman15/BMS_BLE-HA/issues/303),
[@thecodingmax](https://github.com/patman15/BMS_BLE-HA/issues/390),
[@daubman](https://github.com/patman15/BMS_BLE-HA/pull/413),
[@krahabb](https://github.com/patman15/BMS_BLE-HA/pull/468),
[@ardeus-ua](https://github.com/patman15/BMS_BLE-HA/issues/521),
[@GlennDC](https://github.com/patman15/aiobmsble/issues/65),
[@hhgerhard-google](https://github.com/patman15/BMS_BLE-HA/issues/537),
[@crotwell](https://github.com/patman15/aiobmsble/issues/64),
[@dschenzer](https://github.com/patman15/aiobmsble/pull/128),
[@randyoo, @wilcox97](https://github.com/patman15/BMS_BLE-HA/issues/509),
[@darrenjackson72](https://github.com/patman15/BMS_BLE-HA/issues/622),
[@nostroff](https://github.com/patman15/BMS_BLE-HA/issues/621),
[@ppvadmin, @admlaz, @lexxua](https://github.com/patman15/BMS_BLE-HA/issues/655),
[@ryanalden](https://github.com/patman15/BMS_BLE-HA/issues/673),
[@hflocki](https://github.com/patman15/BMS_BLE-HA/issues/692),
[@danilos2k](https://github.com/patman15/BMS_BLE-HA/issues/700),
[@hlathome](https://github.com/patman15/BMS_BLE-HA/issues/452),
[@MartinusTech](https://github.com/patman15/BMS_BLE-HA/issues/729),
[@vtacquet](https://github.com/patman15/BMS_BLE-HA/issues/769),
[@pwbpease](https://github.com/patman15/BMS_BLE-HA/issues/779),
[@sdeguzman](https://github.com/patman15/aiobmsble/pull/26),
[@hardtomakeanadress](https://github.com/patman15/aiobmsble/issues/352),
[@ChristopherJacob](https://github.com/patman15/aiobmsble/pull/149),
[@evgen--](https://github.com/patman15/aiobmsble/pull/267),
[@kixel-cz](https://github.com/patman15/aiobmsble/pull/177),
[@shelhart, @OpenNerdz](https://github.com/patman15/BMS_BLE-HA/issues/812),
[@Skipper-von-Lilly](https://github.com/patman15/BMS_BLE-HA/issues/840),
[@AWcgn](https://github.com/patman15/BMS_BLE-HA/issues/557),
[@jlongman](https://github.com/patman15/aiobmsble/pull/294),
[@aachie, @johed77](https://github.com/patman15/BMS_BLE-HA/issues/819)

</details>

## References
- ANT BMS: [esphome-ant-bms](https://github.com/syssi/esphome-ant-bms/), [ant-bms-ble](https://github.com/yosle/ant-bms-ble)
- Daly BMS: [esp32-smart-bms-simulation](https://github.com/roccotsi2/esp32-smart-bms-simulation)
- EG4 BMS: [dbus-serialbattery](https://github.com/Louisvdw/dbus-serialbattery/issues/400)
- Jikong BMS: [esphome-jk-bms](https://github.com/syssi/esphome-jk-bms)
- JBD BMS: [esphome-jbd-bms](https://github.com/syssi/esphome-jbd-bms)
- D-powercore BMS: [Strom BMS monitor](https://github.com/majonessyltetoy/strom)
- Pro BMS: [@daubman](https://github.com/patman15/aiobmsble/blob/main/docs/pro_bms.md)
- Redodo BMS: [LiTime BMS Bluetooth](https://github.com/calledit/LiTime_BMS_bluetooth)
- TianPower BMS: [esphome-tianpower-bms](https://github.com/syssi/esphome-tianpower-bms)
- Greenway BMS: [surron-light-bee](https://github.com/patagonaa/surron-light-bee)

## License
Apache-2.0, see [LICENSE](LICENSE).

[license-shield]: https://img.shields.io/github/license/patman15/aiobmsble?style=for-the-badge&cacheSeconds=86400
[python-shield]: https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fpatman15%2Faiobmsble%2Fmain%2Fpyproject.toml&style=for-the-badge&cacheSeconds=86400
[releases-shield]: https://img.shields.io/pypi/v/aiobmsble?style=for-the-badge&cacheSeconds=86400
