# ADB SMS/MMS Tools

Two small Python scripts for **sending SMS** and **reading SMS/MMS** over **ADB**, using Android's built-in `content` providers and UI automation (`uiautomator dump`). No Python packages to install; both scripts use the standard library only.

- `send_sms.py`: opens a Messages compose screen with an intent and taps **Send**.
- `read_sms.py`: queries `content://sms` and `content://mms` and prints JSON with bodies, addresses and (optionally) MMS attachment info.
- `SKILL.md`: an agent skill wrapper that tells an AI agent how to call the two scripts (polling with `--latest-timestamp`, reading, sending).

> These scripts assume you have permission to use ADB on the device (USB debugging or wireless debugging) and that the device's messaging stack exposes the standard Telephony providers.

---

## Requirements

On the host:

- Python 3.8+
- `adb` (Android platform-tools) on your `PATH`

On the device:

- USB debugging or Wireless debugging enabled, and this computer authorized
- For sending: Google Messages. `send_sms.py` finds the Send button by Google Messages' own resource id (`Compose:Draft:Send`) or the "Send message" accessibility label, so other messaging apps will likely time out.

---

## Quick start

List devices:

```bash
adb devices -l
```

When more than one device is listed, **always** pass `--serial`. With exactly one device, `--serial` is optional.

The scripts are executable on macOS/Linux (`./send_sms.py ...`). You can also run them as `python3 send_sms.py ...`, or `py -3 send_sms.py ...` on Windows.

---

## send_sms.py

Sends a message by opening the compose UI and tapping the Send button it finds with `uiautomator dump`.

### Send usage

```bash
./send_sms.py --serial <ADB_SERIAL> --to <E164_NUMBER> --body "<message text>"
```

#### Options

- `--serial`  
  ADB device serial (required when more than one device is connected).
- `--to` *(required)*  
  Phone number in E.164 format (example: `+15551234567`).
- `--body` *(required)*  
  Message body. Spaces are fine.
- `--unlock-pin`  
  Digits-only PIN to unlock the device if it's locked.
- `--launch-wait` *(default: 1.0)*  
  Seconds to wait after launching compose before looking for the Send button.
- `--find-timeout` *(default: 8.0)*  
  Seconds to wait for the Send button to appear.
- `--poll` *(default: 0.5)*  
  Polling interval between UI dumps while looking.
- `--dismiss-keyboard`  
  Sends `KEYCODE_BACK` before looking for Send (useful when the keyboard covers it).
- `--dry-run`  
  Does everything except the final tap on Send.

On success it prints `Send success.` and exits 0. A dry run prints nothing and exits 0. If the device is locked and no `--unlock-pin` was given, it prints an error and exits 2.

### Send examples

Send a message:

```bash
./send_sms.py --serial <ADB_SERIAL> --to +15551234567 --body "Test message"
```

Dry run (check that it can find Send, without sending):

```bash
./send_sms.py --serial <ADB_SERIAL> --to +15551234567 --body "Should not send" --dry-run
```

Unlock first (example PIN):

```bash
./send_sms.py --serial <ADB_SERIAL> --to +15551234567 --body "Unlocked send" --unlock-pin 1234
```

### How it works

1. If `--unlock-pin` is given: wakes the screen, swipes up to the PIN prompt, types the PIN as key events and presses Enter.
2. Starts an `android.intent.action.SENDTO` intent with an `smsto:` URI and the body (`cmd activity start`), which opens the compose screen.
3. Uses `uiautomator dump` to read the current UI tree.
4. Finds the Send button by resource id or accessibility label and reads its bounds. If the screen looks locked and a PIN was given, it unlocks and tries once more.
5. Taps the center of the bounds with `input tap`.

---

## read_sms.py

Reads SMS and MMS by querying the Telephony providers with `adb shell content query`, and prints a JSON array, newest first.

- **SMS**: read directly from `content://sms` (includes `address` and `body`).
- **MMS**: read from `content://mms`, with the address resolved through:
  - `content://mms-sms/conversations?simple=true` (thread to `recipient_ids`)
  - `content://mms-sms/canonical-addresses` (recipient id to address)
  - MMS text comes from the `text/plain` parts in `content://mms/part`; if there is none, the MMS subject is used.

### Read usage

```bash
./read_sms.py --serial <ADB_SERIAL> [flags...]
```

#### Output shape

Each element looks like this:

- `kind`: `"sms"` or `"mms"`
- `id`: provider row id
- `thread_id`: conversation id
- `date_ms`: timestamp in milliseconds
- `date_iso_utc`: ISO-8601 UTC timestamp from `date_ms`
- `box`: `"inbox"`, `"sent"`, `"draft"`, `"outbox"`, and for SMS also `"failed"` or `"queued"` (unknown values come through as `"type:N"` or `"msg_box:N"`)
- `address`: SMS sender or recipient; for MMS, all thread recipients joined with `", "`
- `read`: `"0"` or `"1"` (a string, as the provider returns it)
- `body`: message text
- `attachments`: always present; empty for SMS, and for MMS only filled when `--include-attachments` is used. Each item is `{ "ct", "part_id", "seq", "_data", "name", "cl" }`. With `--embed-attachments`, an item also gets `b64` and `b64_bytes` (the base64 data and its byte count), or `b64_error` if the file could not be read.

#### Filtering and formatting flags

- `--latest-timestamp`  
  Print only the timestamp of the newest message, as `{"latest_date_ms": ..., "latest_date_iso_utc": ...}`. Respects `--inbox-only`; other flags are ignored.
- `--inbox-only`  
  Only inbox messages.
- `--limit N`  
  Newest N rows, applied to SMS and to MMS separately, so the combined output can hold up to 2N messages.
- `--offset N`  
  Skip the newest N rows (again per kind), for paging. Use it together with `--limit`; on its own it builds an `offset` clause with no `limit`, which the provider's SQLite rejects.
- `--since-minutes N`  
  Only messages from the last N minutes.
- `--no-sms` / `--no-mms`  
  Leave out one kind.
- `--pretty`  
  Indented JSON instead of compact output.

#### Attachment flags

- `--include-attachments`  
  Fill the `attachments` list for MMS records (the non-text parts in `content://mms/part`).
- `--embed-attachments`  
  Try to read each attachment's `_data` file on the device and base64-encode it into the attachment item. This often fails because of storage permissions; you still get the `_data` path.
- `--embed-max-bytes N` *(default: 256000)*  
  Maximum bytes read per embedded attachment.

### Read examples

Read everything (compact JSON):

```bash
./read_sms.py --serial <ADB_SERIAL>
```

Inbox only, newest 25 of each kind, pretty:

```bash
./read_sms.py --serial <ADB_SERIAL> --inbox-only --limit 25 --pretty
```

Only MMS, with attachment metadata:

```bash
./read_sms.py --serial <ADB_SERIAL> --no-sms --include-attachments --pretty
```

Embed small attachments (base64), up to 128 KB each:

```bash
./read_sms.py --serial <ADB_SERIAL> --no-sms --include-attachments --embed-attachments --embed-max-bytes 131072 --pretty
```

Check the newest message time (cheap polling):

```bash
./read_sms.py --serial <ADB_SERIAL> --latest-timestamp
```

---

## Troubleshooting

### "adb: more than one device/emulator"

Pass `--serial` (both scripts) so every ADB call uses `adb -s <serial> ...`.

### `content query` shows "No result found"

Some URIs differ across OEMs and Android versions. The scripts rely on:

- `content://sms`
- `content://mms`
- `content://mms/part`
- `content://mms-sms/conversations?simple=true`
- `content://mms-sms/canonical-addresses`

If any of those are blocked on your device build, SMS/MMS access may be incomplete.

### Attachments don't embed

Even when `_data` is present, reading the file may be blocked. You still get:

- the MIME type (`ct`)
- the `_data` path on the device
- `b64_error` explaining that nothing was read

### "Timed out waiting for Send button"

The compose screen didn't show a Send button the script recognizes. Make sure Google Messages is the app handling `smsto:`, try `--dismiss-keyboard`, or raise `--launch-wait` / `--find-timeout`.
