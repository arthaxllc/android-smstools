# ADB SMS/MMS Tools

Two small Python scripts for **sending SMS** and **reading SMS/MMS** over **ADB** using Android’s built-in `content` provider and UI automation (`uiautomator dump`).

- `send_sms.py` — launches a Messages compose intent and taps **Send**.
- `read_sms.py` — queries `content://sms` + `content://mms-sms/conversations` and returns JSON with bodies, addresses, and (optionally) MMS attachments.

> These scripts assume you have permission to use ADB on the device (USB debugging / wireless debugging) and that the device’s messaging stack exposes the standard Telephony providers.

---

## Requirements

On the host:

- Python 3.8+
- `adb` (Android platform-tools) available in `PATH`

On the device:

- USB debugging or Wireless debugging enabled
- A Messages app that responds to the `smsto:` intent (most do)

---

## Quick start

List devices:

```bash
adb devices -l
```

When more than one device is listed, **always** pass `--serial`.

---

## send_sms.py

Send a message by launching compose UI and tapping the Send button discovered via `uiautomator dump`.

### Send Usage

```bash
./send_sms.py --serial <ADB_SERIAL> --to <E164_NUMBER> --body "<message text>"
```

#### Options

- `--serial`  
  ADB device serial (required when multiple devices are connected).
- `--to` *(required)*  
  Phone number in E.164 format (example: `+18008675309`).
- `--body` *(required)*  
  Message body.
- `--unlock-pin`  
  Digits-only PIN to unlock device if it’s locked.
- `--launch-wait` *(default: 1.0)*  
  Seconds to wait after launching compose before searching for the Send button.
- `--find-timeout` *(default: 8.0)*  
  Seconds to wait for the Send button to appear.
- `--poll` *(default: 0.5)*  
  Polling interval for repeated UI dumps while searching.
- `--dismiss-keyboard`  
  Sends `KEYCODE_BACK` before tapping Send (useful when the keyboard overlays Send).
- `--dry-run`  
  Performs everything except the final tap on Send.

### Send Examples

Send a message:

```bash
./send_sms.py --serial 192.168.1.67:40167 --to +18008675309 --body "Test message"
```

Dry-run (verify it can find Send without sending):

```bash
./send_sms.py --serial 192.168.1.67:40167 --to +18008675309 --body "Should not send" --dry-run
```

Unlock first (PIN shown as example):

```bash
./send_sms.py --serial 192.168.1.67:40167 --to +18008675309 --body "Unlocked send" --unlock-pin 1234
```

### How it works (high-level)

1. Uses `am start` with an `smsto:` intent to open a compose window.
2. Uses `uiautomator dump` to pull the current UI tree.
3. Finds the Send button by resource-id/description heuristics and extracts its bounds.
4. Taps the center of the bounds with `input tap`.

---

## read_sms.py

Reads both SMS and MMS by querying Telephony providers via `adb shell content query`. Returns a JSON array.

- **SMS**: read directly from `content://sms` (includes `address` + `body`).
- **MMS**: read from `content://mms`, with sender/recipient resolution via:
  - `content://mms-sms/conversations?simple=true` (maps thread → `recipient_ids`)
  - `content://mms-sms/canonical-addresses` (maps recipient id → address/display label)
  - MMS text is pulled from `content://mms/part` (text parts only)
  - MMS attachments can be listed and optionally embedded (base64) using `_data` paths.

### Read Usage

```bash
./read_sms.py --serial <ADB_SERIAL> [flags...]
```

#### Output shape

Each element is a dict like:

- Common fields:
  - `kind`: `"sms"` or `"mms"`
  - `box`: `"inbox"` or `"sent"`
  - `id`: provider row id
  - `thread_id`: conversation/thread id (SMS may expose it differently; script normalizes as available)
  - `address`: SMS sender/recipient address; for MMS resolved via canonical addresses / conversation recipient ids
  - `read`: `0/1`
  - `date_ms`: timestamp in milliseconds
  - `date_iso_utc`: ISO-8601 UTC timestamp derived from `date_ms`
  - `body`: message text

- MMS-only fields (when present):
  - `attachments`: list of `{ "ct": <mime>, "_data": <device path>, "name": <optional> }`
  - `attachments_embed`: list of embedded attachment objects when `--embed-attachments` is used

#### Filtering & formatting flags

- `--latest-timestamp`  
  Return only the timestamp of the last message (JSON with `latest_date_ms` and `latest_date_iso_utc`).
- `--inbox-only`  
  Only messages where the script identifies the box as inbox.
- `--limit N`  
  Limits results (implemented via `--sort "date DESC limit N"` where supported).
- `--since-minutes N`  
  Only include messages newer than N minutes.
- `--no-sms` / `--no-mms`  
  Restrict to one kind.
- `--pretty`  
  Pretty-prints JSON (indentation) instead of compact output.

#### Attachments flags

- `--include-attachments`  
  Populate the `attachments` list for MMS records (queries `content://mms/part` for non-text parts).
- `--embed-attachments`  
  Attempts to read each attachment’s `_data` file and base64-encode it into `attachments_embed`.
  - This will likely fail due to sandbox/permission restrictions (you’ll still get `_data` paths).
- `--max-embed-bytes N` *(default: 262144)*  
  Maximum bytes to read per embedded attachment (prevents giant blobs).

### Read Examples

Read everything (compact JSON):

```bash
./read_sms.py --serial 192.168.1.67:40167
```

Inbox only, last 25 items, pretty:

```bash
./read_sms.py --serial 192.168.1.67:40167 --inbox-only --limit 25 --pretty
```

Only MMS with attachment metadata:

```bash
./read_sms.py --serial 192.168.1.67:40167 --no-sms --include-attachments --pretty
```

Embed small attachments (base64) up to 128KB each:

```bash
./read_sms.py --serial 192.168.1.67:40167 --no-sms --include-attachments --embed-attachments --max-embed-bytes 131072 --pretty
```

---

## Common troubleshooting

### “adb: more than one device/emulator”

Pass `--serial` (both scripts) so every ADB call uses `adb -s <serial> ...`.

### `content query` shows “No result found”

Some URIs differ across OEMs/Android versions. The scripts rely on:

- `content://sms`
- `content://mms`
- `content://mms/part`
- `content://mms-sms/conversations?simple=true`
- `content://mms-sms/canonical-addresses`

If any of those are blocked by your device build, MMS/SMS access may be incomplete.

### Attachments don’t embed

Even when `_data` is present, reading it may be restricted. In that case you’ll still get:

- MIME type (`ct`)
- `_data` path on-device

If the file is readable, embedding will appear under `attachments_embed`.
