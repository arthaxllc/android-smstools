#!/usr/bin/env python3
"""
Send an SMS via Google Messages on Android using ADB.

Flow:
1) (Optional) Wake + unlock with PIN (UI automation)
2) Launch SMS compose (SENDTO smsto:)
3) Dump UI hierarchy
4) Find Send button
5) Tap Send
6) Print "Send success."

Notes:
- UI automation, not silent SMS.
- Serial optional if only one device is connected.
- Robust handling of spaces in message body.
- Graceful failure if device is locked and --unlock-pin is not supplied.

Unlock hardening:
- Uses digit keyevents (KEYCODE_0..9) instead of `input text` (lockscreen often blocks IME injection).
- Wake + swipe up twice to reliably reach the bouncer.
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass


# ──────────────────────────────────────────────────────────────
# Data structures
# ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Bounds:
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def center(self) -> tuple[int, int]:
        return ((self.x1 + self.x2) // 2, (self.y1 + self.y2) // 2)


BOUNDS_RE = re.compile(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"')


# ──────────────────────────────────────────────────────────────
# ADB helpers
# ──────────────────────────────────────────────────────────────

def run_adb(serial: str | None, *args: str, timeout: int = 20) -> str:
    cmd = ["adb"]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)

    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(
            f"ADB failed (rc={p.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{p.stdout}\nSTDERR:\n{p.stderr}"
        )
    return p.stdout.strip()


def ensure_single_device_or_serial(serial: str | None) -> None:
    if serial:
        return
    out = run_adb(None, "devices", "-l")
    lines = [l for l in out.splitlines() if "\tdevice" in l]
    if not lines:
        raise RuntimeError("No adb devices attached/authorized.")
    if len(lines) > 1:
        raise RuntimeError(
            "Multiple adb devices detected. Re-run with --serial.\n"
            + "\n".join(lines)
        )


# ──────────────────────────────────────────────────────────────
# Compose / UI logic
# ──────────────────────────────────────────────────────────────

def start_compose(serial: str | None, to: str, body: str) -> None:
    # Entire remote command is a single shell string so body can contain spaces safely.
    remote = (
        "cmd activity start --user 0 "
        "-a android.intent.action.SENDTO "
        f"-d {shlex.quote('smsto:' + to)} "
        f"--es sms_body {shlex.quote(body)}"
    )
    run_adb(serial, "shell", remote)


def dump_ui_xml(serial: str | None) -> str:
    run_adb(serial, "shell", "uiautomator", "dump", "/sdcard/ui.xml")
    return run_adb(serial, "shell", "cat", "/sdcard/ui.xml")


def ui_looks_locked(xml: str) -> bool:
    # When locked, uiautomator dump typically shows SystemUI keyguard/scrim.
    return 'package="com.android.systemui"' in xml


def find_send_button_bounds(xml: str) -> Bounds | None:
    # Prefer the tag you saw in your dump
    m = re.search(r'resource-id="Compose:Draft:Send"[^>]*' + BOUNDS_RE.pattern, xml)
    if m:
        return Bounds(*map(int, m.groups()))
    # Fallback by accessibility label
    m = re.search(r'content-desc="Send message"[^>]*' + BOUNDS_RE.pattern, xml)
    if m:
        return Bounds(*map(int, m.groups()))
    return None


# ──────────────────────────────────────────────────────────────
# Input helpers
# ──────────────────────────────────────────────────────────────

def tap(serial: str | None, x: int, y: int) -> None:
    run_adb(serial, "shell", "input", "tap", str(x), str(y))


def keyevent(serial: str | None, key: str) -> None:
    run_adb(serial, "shell", "input", "keyevent", key)


def swipe_up(serial: str | None) -> None:
    # Tuned for your Pixel dump size [0,0][960,2142] but works generally.
    run_adb(serial, "shell", "input", "swipe", "480", "1850", "480", "450", "220")


def type_pin_keyevents(serial: str | None, pin: str, inter_key_delay: float = 0.06) -> None:
    for ch in pin:
        if ch < "0" or ch > "9":
            raise ValueError("--unlock-pin must be digits only for keyevent entry.")
        keyevent(serial, f"KEYCODE_{ch}")
        time.sleep(inter_key_delay)


# ──────────────────────────────────────────────────────────────
# Unlock logic
# ──────────────────────────────────────────────────────────────

class DeviceLockedError(RuntimeError):
    pass


def unlock_with_pin(serial: str | None, pin: str, timeout_s: float = 12.0) -> None:
    """
    Wake device, reveal bouncer, enter PIN via KEYCODE digits, press ENTER.
    Verify unlock by checking that UI dump is no longer SystemUI.
    """
    # Wake and nudge out of AOD
    keyevent(serial, "KEYCODE_WAKEUP")
    time.sleep(0.25)
    keyevent(serial, "KEYCODE_MENU")  # helps on some builds to bring up bouncer
    time.sleep(0.25)

    # If already unlocked, bail
    try:
        if not ui_looks_locked(dump_ui_xml(serial)):
            return
    except Exception:
        pass

    # Swipe up (sometimes needs two swipes to get to PIN prompt)
    swipe_up(serial)
    time.sleep(0.45)
    swipe_up(serial)
    time.sleep(0.45)

    # Enter PIN using keyevents (more reliable than `input text` on lockscreen)
    type_pin_keyevents(serial, pin)
    time.sleep(0.08)
    keyevent(serial, "KEYCODE_ENTER")

    # Verify unlock by UI dump (repeat; Wi-Fi ADB can be jittery)
    start = time.time()
    last_xml = ""
    while time.time() - start < timeout_s:
        try:
            last_xml = dump_ui_xml(serial)
            if not ui_looks_locked(last_xml):
                return
        except Exception:
            pass
        time.sleep(0.35)

    raise TimeoutError(
        "Tried to unlock with PIN but UI still appears locked.\n"
        f"Last UI dump (truncated):\n{last_xml[:700]}"
    )


# ──────────────────────────────────────────────────────────────
# Wait/retry logic
# ──────────────────────────────────────────────────────────────

def wait_for_send_button(
    serial: str | None,
    timeout_s: float,
    poll_s: float,
    *,
    allow_locked: bool,
) -> Bounds:
    start = time.time()
    last_xml = ""

    while time.time() - start < timeout_s:
        last_xml = dump_ui_xml(serial)

        if ui_looks_locked(last_xml):
            if allow_locked:
                raise DeviceLockedError("Device is locked.")
            raise DeviceLockedError(
                "Device appears locked (SystemUI keyguard). Unlock manually or pass --unlock-pin."
            )

        b = find_send_button_bounds(last_xml)
        if b:
            return b

        time.sleep(poll_s)

    raise TimeoutError(
        f"Timed out waiting for Send button.\nLast UI dump (truncated):\n{last_xml[:700]}"
    )


# ──────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", help="ADB device serial (optional if only one device).")
    ap.add_argument("--to", required=True, help="Phone number in E.164 (e.g. +13127740097).")
    ap.add_argument("--body", required=True, help="Message body (spaces supported).")
    ap.add_argument("--unlock-pin", help="PIN (digits only) to unlock device if locked.")
    ap.add_argument("--launch-wait", type=float, default=1.0, help="Seconds to wait after launching compose.")
    ap.add_argument("--find-timeout", type=float, default=8.0, help="Seconds to wait for Send button.")
    ap.add_argument("--poll", type=float, default=0.5, help="Polling interval for UI dump.")
    ap.add_argument("--dismiss-keyboard", action="store_true", help="Send BACK before tapping Send.")
    ap.add_argument("--dry-run", action="store_true", help="Do everything except tapping Send.")
    args = ap.parse_args()

    ensure_single_device_or_serial(args.serial)

    # Proactive unlock if requested
    if args.unlock_pin:
        unlock_with_pin(args.serial, args.unlock_pin)

    # Launch compose UI
    start_compose(args.serial, args.to, args.body)
    time.sleep(args.launch_wait)

    if args.dismiss_keyboard:
        keyevent(args.serial, "KEYCODE_BACK")
        time.sleep(0.35)

    # Find Send button; if locked and PIN provided, unlock+retry once.
    try:
        bounds = wait_for_send_button(
            args.serial,
            timeout_s=args.find_timeout,
            poll_s=args.poll,
            allow_locked=bool(args.unlock_pin),
        )
    except DeviceLockedError as e:
        if args.unlock_pin:
            unlock_with_pin(args.serial, args.unlock_pin)
            time.sleep(0.5)
            bounds = wait_for_send_button(
                args.serial,
                timeout_s=args.find_timeout,
                poll_s=args.poll,
                allow_locked=False,
            )
        else:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2

    if args.dry_run:
        return 0

    tap(args.serial, *bounds.center)
    print("Send success.")
    return 0


if __name__ == "__main__":
    sys.exit(main())