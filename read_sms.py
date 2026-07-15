#!/usr/bin/env python3
import argparse
import base64
import json
import re
import subprocess
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# =============================================================================
# Time helpers
# =============================================================================

def iso_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")

# =============================================================================
# ADB exec (quoted-shell style REQUIRED)
# =============================================================================

def run_adb_shell(serial: Optional[str], shell_cmd: str, timeout: int = 60) -> str:
    cmd = ["adb"]
    if serial:
        cmd += ["-s", serial]
    cmd += ["shell", shell_cmd]
    p = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )
    if p.returncode != 0:
        raise RuntimeError(
            f"ADB failed ({p.returncode})\nCMD: {' '.join(cmd)}\n"
            f"STDERR:\n{p.stderr}\nSTDOUT:\n{p.stdout}"
        )
    return p.stdout


def run_adb_shell_bytes(serial: Optional[str], shell_cmd: str, timeout: int = 60) -> bytes:
    cmd = ["adb"]
    if serial:
        cmd += ["-s", serial]
    cmd += ["shell", shell_cmd]
    p = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    if p.returncode != 0:
        raise RuntimeError(
            f"ADB failed ({p.returncode})\nCMD: {' '.join(cmd)}\n"
            f"STDERR:\n{p.stderr.decode(errors='replace')}"
        )
    return p.stdout


def content_query(
    *,
    serial: Optional[str],
    uri: str,
    projection: Optional[List[str]] = None,
    where: Optional[str] = None,
    sort: Optional[str] = None,
    timeout: int = 60,
) -> str:
    cmd = f"content query --uri {uri}"
    if projection:
        cmd += f" --projection {','.join(projection)}"
    if where:
        cmd += f' --where "{where}"'
    if sort:
        cmd += f' --sort "{sort}"'
    return run_adb_shell(serial, cmd, timeout)

# =============================================================================
# Robust content parser (commas + multiline)
# =============================================================================

ROW_RE = re.compile(r"^\s*Row:\s*\d+\s*(.*)$", re.DOTALL)
KEY_BOUNDARY_RE = re.compile(r"(?:(?:^|,\s+))([A-Za-z0-9_]+)=")

def stitch_rows(raw: str) -> List[str]:
    rows, cur = [], []
    for line in raw.splitlines():
        if line.lstrip().startswith("Row:"):
            if cur:
                rows.append("\n".join(cur))
                cur = []
            cur.append(line.lstrip())
        else:
            if cur:
                cur.append(line)
    if cur:
        rows.append("\n".join(cur))
    return rows

def parse_content_rows(raw: str) -> List[Dict[str, str]]:
    out = []
    for blob in stitch_rows(raw):
        m = ROW_RE.match(blob)
        if not m:
            continue
        payload = m.group(1).lstrip()
        keys = list(KEY_BOUNDARY_RE.finditer(payload))
        if not keys:
            continue
        row = {}
        for i, k in enumerate(keys):
            start = k.end()
            end = keys[i + 1].start() if i + 1 < len(keys) else len(payload)
            row[k.group(1)] = payload[start:end].rstrip()
        out.append(row)
    return out

# =============================================================================
# Data model
# =============================================================================

@dataclass
class Message:
    kind: str
    id: str
    thread_id: str
    date_ms: int
    box: str
    address: str
    read: Optional[str]
    body: str
    attachments: List[Dict[str, Any]]

def int_or_zero(v: str) -> int:
    try:
        return int(v)
    except Exception:
        return 0

def sms_box_from_type(t: str) -> str:
    return {
        "1": "inbox",
        "2": "sent",
        "3": "draft",
        "4": "outbox",
        "5": "failed",
        "6": "queued",
    }.get(t, f"type:{t}")

def mms_box_from_msg_box(b: str) -> str:
    return {
        "1": "inbox",
        "2": "sent",
        "3": "draft",
        "4": "outbox",
    }.get(b, f"msg_box:{b}")

# =============================================================================
# Address resolution (canonical-addresses via conversations)
# =============================================================================

def build_canonical_map(serial: Optional[str]) -> Dict[str, str]:
    raw = content_query(
        serial=serial,
        uri="content://mms-sms/canonical-addresses",
        projection=["_id", "address"],
        sort="_id DESC",
    )
    return {r["_id"]: r.get("address", "") for r in parse_content_rows(raw) if "_id" in r}

def build_thread_to_recipient_ids(serial: Optional[str]) -> Dict[str, str]:
    raw = content_query(
        serial=serial,
        uri="content://mms-sms/conversations?simple=true",
        projection=["_id", "recipient_ids"],
    )
    return {r["_id"]: r.get("recipient_ids", "") for r in parse_content_rows(raw) if "_id" in r}

def resolve_address(thread_id: str, thread_map: Dict[str, str], canon: Dict[str, str]) -> str:
    ids = thread_map.get(thread_id, "").split()
    return ", ".join(canon.get(i, i) for i in ids if i)

# =============================================================================
# MMS parts + attachments
# =============================================================================

def chunk(seq: List[str], n: int) -> List[List[str]]:
    return [seq[i:i+n] for i in range(0, len(seq), n)]

def try_read_attachment_b64(serial: Optional[str], path: str, max_bytes: int):
    if not path or path.upper() == "NULL":
        return None, "no_path", None
    safe = path.replace("'", r"'\''")
    data = run_adb_shell_bytes(
        serial,
        f"sh -c 'head -c {max_bytes} \"{safe}\" 2>/dev/null || true'",
    )
    if not data:
        return None, "permission_or_empty", None
    return base64.b64encode(data).decode(), None, len(data)

def fetch_mms_parts(serial, mids, include_attachments, embed_attachments, embed_max_bytes):
    text_by_mid = defaultdict(list)
    attach_by_mid = defaultdict(list)

    for group in chunk(mids, 50):
        raw = content_query(
            serial=serial,
            uri="content://mms/part",
            projection=["_id", "mid", "seq", "ct", "text", "_data", "name", "cl"],
            where=f"mid IN ({','.join(group)})",
            sort="_id ASC",
            timeout=120,
        )
        for r in parse_content_rows(raw):
            mid = r.get("mid", "")
            ct = (r.get("ct") or "").lower()
            seq = int_or_zero(r.get("seq", "0"))

            if ct == "text/plain":
                text_by_mid[mid].append((seq, r.get("text", "")))
                continue

            if not include_attachments:
                continue

            att = {
                "ct": ct,
                "part_id": r.get("_id"),
                "seq": seq,
                "_data": r.get("_data"),
                "name": r.get("name"),
                "cl": r.get("cl"),
            }

            if embed_attachments and r.get("_data"):
                b64, err, n = try_read_attachment_b64(serial, r["_data"], embed_max_bytes)
                if b64:
                    att["b64"] = b64
                    att["b64_bytes"] = n
                else:
                    att["b64_error"] = err

            attach_by_mid[mid].append(att)

    return (
        {mid: "".join(t for _, t in sorted(parts)) for mid, parts in text_by_mid.items()},
        attach_by_mid,
    )

# =============================================================================
# Fetch SMS / MMS
# =============================================================================

def fetch_sms(serial, inbox_only, limit, offset, since_ms):
    where = []
    if inbox_only:
        where.append("type=1")
    if since_ms:
        where.append(f"date>={since_ms}")
    raw = content_query(
        serial=serial,
        uri="content://sms",
        projection=["_id", "thread_id", "address", "body", "date", "type", "read"],
        where=" AND ".join(where) if where else None,
        sort=f"date DESC{' limit ' + str(limit) if limit else ''}{' offset ' + str(offset) if offset else ''}",
    )
    msgs = []
    for r in parse_content_rows(raw):
        msgs.append(Message(
            kind="sms",
            id=r["_id"],
            thread_id=r["thread_id"],
            date_ms=int(r["date"]),
            box=sms_box_from_type(r["type"]),
            address=r.get("address", ""),
            read=r.get("read"),
            body=r.get("body", ""),
            attachments=[],
        ))
    return msgs

def fetch_mms(serial, inbox_only, include_attachments, embed_attachments, embed_max_bytes, limit, offset, since_ms):
    where = []
    if inbox_only:
        where.append("msg_box=1")
    if since_ms:
        where.append(f"date>={since_ms // 1000}")

    raw = content_query(
        serial=serial,
        uri="content://mms",
        projection=["_id", "thread_id", "date", "msg_box", "read", "sub"],
        where=" AND ".join(where) if where else None,
        sort=f"date DESC{' limit ' + str(limit) if limit else ''}{' offset ' + str(offset) if offset else ''}",
    )
    rows = parse_content_rows(raw)

    canon = build_canonical_map(serial)
    thread_map = build_thread_to_recipient_ids(serial)

    mids = [r["_id"] for r in rows]
    text_by_mid, attach_by_mid = fetch_mms_parts(
        serial, mids, include_attachments, embed_attachments, embed_max_bytes
    )

    msgs = []
    for r in rows:
        body = text_by_mid.get(r["_id"], "") or r.get("sub", "")
        msgs.append(Message(
            kind="mms",
            id=r["_id"],
            thread_id=r["thread_id"],
            date_ms=int(r["date"]) * 1000,
            box=mms_box_from_msg_box(r["msg_box"]),
            address=resolve_address(r["thread_id"], thread_map, canon),
            read=r.get("read"),
            body=body,
            attachments=attach_by_mid.get(r["_id"], []),
        ))
    return msgs

# =============================================================================
# Latest Timestamp Logic
# =============================================================================

def do_latest_timestamp(serial: Optional[str], inbox_only: bool) -> None:
    # SMS
    where_sms = "type=1" if inbox_only else None
    raw_sms = content_query(
        serial=serial,
        uri="content://sms",
        projection=["date"],
        where=where_sms,
        sort="date DESC limit 1",
    )
    rows_sms = parse_content_rows(raw_sms)
    t_sms = int_or_zero(rows_sms[0].get("date", "0")) if rows_sms else 0

    # MMS (date is in seconds)
    where_mms = "msg_box=1" if inbox_only else None
    raw_mms = content_query(
        serial=serial,
        uri="content://mms",
        projection=["date"],
        where=where_mms,
        sort="date DESC limit 1",
    )
    rows_mms = parse_content_rows(raw_mms)
    t_mms = (int_or_zero(rows_mms[0].get("date", "0")) * 1000) if rows_mms else 0

    latest = max(t_sms, t_mms)
    print(json.dumps({
        "latest_date_ms": latest,
        "latest_date_iso_utc": iso_utc(latest),
    }))

# =============================================================================
# Main
# =============================================================================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", help="ADB device serial (optional if only one device).")
    ap.add_argument("--latest-timestamp", action="store_true", help="Return only the timestamp of the last message.")
    ap.add_argument("--inbox-only", action="store_true", help="Only show messages in the inbox.")
    ap.add_argument("--no-sms", action="store_true", help="Exclude SMS messages.")
    ap.add_argument("--no-mms", action="store_true", help="Exclude MMS messages.")
    ap.add_argument("--include-attachments", action="store_true", help="Include MMS attachment metadata.")
    ap.add_argument("--embed-attachments", action="store_true", help="Embed attachment content as base64.")
    ap.add_argument("--embed-max-bytes", type=int, default=256_000, help="Max bytes to read for embedded attachments (default: 256000).")
    ap.add_argument("--limit", type=int, help="Limit the number of messages returned.")
    ap.add_argument("--offset", type=int, help="Offset for pagination.")
    ap.add_argument("--since-minutes", type=int, help="Fetch messages from the last N minutes.")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    args = ap.parse_args()

    if args.latest_timestamp:
        do_latest_timestamp(args.serial, args.inbox_only)
        return

    since_ms = int(time.time() * 1000) - args.since_minutes * 60_000 if args.since_minutes else None

    msgs = []
    if not args.no_sms:
        msgs += fetch_sms(args.serial, args.inbox_only, args.limit, args.offset, since_ms)
    if not args.no_mms:
        msgs += fetch_mms(
            args.serial,
            args.inbox_only,
            args.include_attachments,
            args.embed_attachments,
            args.embed_max_bytes,
            args.limit,
            args.offset,
            since_ms,
        )

    msgs.sort(key=lambda m: m.date_ms, reverse=True)

    out = [{
        "kind": m.kind,
        "id": m.id,
        "thread_id": m.thread_id,
        "date_ms": m.date_ms,
        "date_iso_utc": iso_utc(m.date_ms),
        "box": m.box,
        "address": m.address,
        "read": m.read,
        "body": m.body,
        "attachments": m.attachments,
    } for m in msgs]

    print(json.dumps(out, indent=2 if args.pretty else None, ensure_ascii=False))


if __name__ == "__main__":
    main()