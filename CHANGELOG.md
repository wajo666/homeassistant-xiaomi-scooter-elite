# Changelog

## [0.2.1] - 2026-11-29

### Added
- Brand icon (shown in Home Assistant and HACS).

## [0.2.0] - 2026-11-29

First public release.

### Added
- HACS support, MIT license, README, CHANGELOG, CI (hassfest, HACS validation, tests).
- Supported-model list: Elite (verified), 4 Pro 2nd Gen `t2336` (experimental). Setup aborts with a clear message for other scooters.
- Bluetooth discovery only for supported scooters (MiBeacon product id), not for every Xiaomi FE95 device.
- Translated entity names (English, Slovak) and Slovak setup texts.
- PIN and key validation in the setup forms; model choice in manual setup.

### Changed
- No extra Python requirements: RC4 for the cloud API is built in (pycryptodome dropped); requests, cryptography and bleak-retry-connector come with Home Assistant.
- Unused password / e-mail 2FA login code removed (the login link is used).
- Options: the read interval defaults to the stored value; works with current Home Assistant options flow.
- The motor temperature sensor is named "Motor temperature".

## [0.1.0] - 2026-11-21

Private version: BLE login and MIoT reads, login-link setup, ride history, stored last values.
