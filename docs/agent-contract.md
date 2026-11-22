# Agent contract

## Purpose and layout

This repository contains two Python scripts for Android SMS/MMS access over ADB:
`send_sms.py` sends through the Messages compose UI; `read_sms.py` reads SMS/MMS data.

## Requirements and commands

- Host: Python 3.8+ and Android platform-tools (`adb`) on `PATH`.
- Device: Android with USB or wireless debugging enabled.
- When more than one device is connected, pass `--serial` to every script.
- Use `python3 send_sms.py ...` on macOS/Linux and `py -3 send_sms.py ...` on Windows; use the equivalent invocation for `read_sms.py`.
- The README documents `--dry-run` for the send path. There is no checked-in automated test or build suite.

## Safety boundaries

- Sending an SMS acts on a real device and sends a real message. Do not run the send path unless the user explicitly requests that message be sent; use `--dry-run` for safe workflow inspection.
- Reading messages can expose private SMS/MMS content and attachments. Do not connect to a live device or read data unless the user requests it.
- Never copy device serials, phone numbers, message content, PINs, or attachments into committed files or logs.

## Completion evidence

For code-only changes, review the diff and use Python syntax checks when available. Do not claim device behavior was validated unless it was tested on a specifically authorized test device.
