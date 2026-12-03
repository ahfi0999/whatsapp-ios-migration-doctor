#!/usr/bin/env python3
"""Find the message that breaks WhatsApp's "Move chats to iOS" export.

Works on a decrypted copy of the Android message database (msgstore.db).
The file is opened read-only and nothing is sent anywhere.

Commands
    scan    list messages known to break the export
    locate  turn the percentage where "Preparing" stopped into a date range
    stats   show totals and where the progress bar is expected to finish

Run `python wa_migration_doctor.py <command> --help` for options.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

__version__ = "1.0.0"

# How far above the failing message the progress bar was seen to stop.
# WhatsApp counts finished chunks from several workers, so the number on
# screen can run a little ahead of the message that actually fails.
DEFAULT_SLACK = 3

KINDS = {
    0: "text", 1: "photo", 2: "audio", 3: "video", 4: "contact card",
    5: "location", 7: "system notice", 9: "document", 13: "GIF",
    15: "deleted message", 16: "live location", 20: "sticker",
    42: "view-once photo", 43: "view-once video", 66: "poll", 90: "call",
}


class DoctorError(Exception):
    """A problem the user can act on (wrong file, old schema, bad option)."""


# --------------------------------------------------------------------------
# database access
# --------------------------------------------------------------------------

def open_readonly(path: str) -> sqlite3.Connection:
    p = Path(path)
    if not p.is_file():
        raise DoctorError(f"file not found: {path}")
    with p.open("rb") as fh:
        if fh.read(15) != b"SQLite format 3":
            raise DoctorError(
                f"{p.name} is not a readable SQLite database. If it ends in "
                ".crypt14 or .crypt15 it is still encrypted; decrypt it first "
                "(see the README)."
            )
    con = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
    # Message text can contain bytes that are not valid UTF-8.
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def _names(con: sqlite3.Connection, kind: str) -> set[str]:
    return {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type = ?", (kind,))}


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}


class Store:
    """Read-only view of the parts of msgstore.db this tool needs."""

    REQUIRED = {"_id", "chat_row_id", "from_me", "message_type", "text_data",
                "timestamp"}

    def __init__(self, con: sqlite3.Connection):
        self.con = con
        tables = _names(con, "table")
        if "message" not in tables:
            raise DoctorError(
                "no 'message' table found. This does not look like a current "
                "WhatsApp msgstore.db (very old backups use a different layout)."
            )
        missing = self.REQUIRED - _columns(con, "message")
        if missing:
            raise DoctorError(
                "the message table is missing columns: " + ", ".join(sorted(missing)))
        # The view leaves out chats the user has cleared, which is what the
        # exporter reads too. Fall back to the table when it is absent.
        views = _names(con, "view")
        self.src = "available_message_view" if "available_message_view" in views else "message"
        self.has_media = "message_media" in tables
        self.has_chat = {"chat", "jid"} <= tables
        self.has_status = "status" in _columns(con, "message")
        self.total = self._one(f"SELECT COUNT(*) FROM {self.src}")
        self.media = self._one(
            f"SELECT COUNT(*) FROM message_media WHERE message_row_id IN "
            f"(SELECT _id FROM {self.src})") if self.has_media else 0

    def _one(self, sql: str, args: tuple = ()):
        row = self.con.execute(sql, args).fetchone()
        return row[0] if row else None

    @property
    def denominator(self) -> int:
        """What 100% means on the progress bar: messages plus media rows."""
        return self.total + self.media

    def rank(self, message_id: int) -> int:
        return self._one(f"SELECT COUNT(*) FROM {self.src} WHERE _id <= ?", (message_id,))

    def bar_position(self, message_id: int) -> float:
        """Percentage the bar shows when this message is being processed."""
        if not self.denominator:
            return 0.0
        return 100.0 * self.rank(message_id) / self.denominator

    def finish_percent(self) -> float:
        """Where the bar sits once every message is done (it then jumps to 100)."""
        if not self.denominator:
            return 100.0
        return 100.0 * self.total / self.denominator

    def id_at_rank(self, rank: int):
        if self.total == 0:
            return None
        rank = max(0, min(rank, self.total - 1))
        return self._one(
            f"SELECT _id FROM {self.src} ORDER BY _id LIMIT 1 OFFSET ?", (rank,))

    def timestamp(self, message_id: int):
        return self._one(f"SELECT timestamp FROM {self.src} WHERE _id = ?", (message_id,))

    def chat_label(self, chat_row_id: int, show_names: bool) -> str:
        if not self.has_chat:
            return f"chat #{chat_row_id}"
        row = self.con.execute(
            "SELECT j.user, j.server, c.subject FROM chat c "
            "JOIN jid j ON j._id = c.jid_row_id WHERE c._id = ?", (chat_row_id,)).fetchone()
        if not row:
            return f"chat #{chat_row_id} (chat record missing)"
        user, server, subject = row
        if server == "g.us":
            return f"group \"{subject}\"" if show_names else f"group chat #{chat_row_id}"
        if server == "newsletter":
            return f"channel \"{subject}\"" if show_names else f"channel #{chat_row_id}"
        if not user:
            return f"chat #{chat_row_id}"
        return "+" + user if show_names else mask_number(user)

    # ---- checks ----------------------------------------------------------

    def suspects(self) -> list[dict]:
        status = "status" if self.has_status else "NULL"
        found = []
        checks = (
            ("empty-text",
             "text message with no text stored",
             "known to stop the export",
             "message_type = 0 AND text_data IS NULL"),
            ("literal-null",
             "text message whose text is the word \"null\"",
             "reported next to broken messages; delete it if it follows one",
             "message_type = 0 AND LOWER(TRIM(text_data)) = 'null'"),
        )
        for code, what, why, cond in checks:
            for mid, chat, from_me, ts, st in self.con.execute(
                    f"SELECT _id, chat_row_id, from_me, timestamp, {status} "
                    f"FROM {self.src} WHERE {cond} ORDER BY _id"):
                found.append({
                    "check": code, "what": what, "why": why,
                    "message_id": mid, "chat_row_id": chat,
                    "sent_by_you": bool(from_me), "timestamp_ms": ts,
                    "never_sent": bool(from_me) and st == 0,
                    "bar_position": round(self.bar_position(mid), 2),
                })
        found.sort(key=lambda s: s["message_id"])
        return found

    def context(self, chat_row_id: int, timestamp_ms: int, count: int) -> list[dict]:
        """Messages around a point in one chat. Never returns message text."""
        status = "status" if self.has_status else "NULL"
        cols = f"_id, timestamp, from_me, message_type, LENGTH(text_data), {status}"
        before = self.con.execute(
            f"SELECT {cols} FROM {self.src} WHERE chat_row_id = ? AND timestamp < ? "
            f"ORDER BY timestamp DESC, _id DESC LIMIT ?",
            (chat_row_id, timestamp_ms, count)).fetchall()
        after = self.con.execute(
            f"SELECT {cols} FROM {self.src} WHERE chat_row_id = ? AND timestamp >= ? "
            f"ORDER BY timestamp, _id LIMIT ?",
            (chat_row_id, timestamp_ms, count + 1)).fetchall()
        return [{"message_id": r[0], "timestamp_ms": r[1], "sent_by_you": bool(r[2]),
                 "kind": KINDS.get(r[3], f"type {r[3]}"), "text_length": r[4],
                 "status": r[5]} for r in list(reversed(before)) + after]


# --------------------------------------------------------------------------
# formatting
# --------------------------------------------------------------------------

def mask_number(user: str) -> str:
    """12025550111 -> +12******111, enough to recognise, not to publish."""
    if len(user) <= 5:
        return "+" + "*" * len(user)
    return "+" + user[:2] + "*" * (len(user) - 5) + user[-3:]


def when(ms) -> str:
    if not ms or ms < 10 ** 11:
        return "unknown time"
    return time.strftime("%d %b %Y, %I:%M %p", time.localtime(ms / 1000))


def describe(store: Store, s: dict, show_names: bool, context: int) -> list[str]:
    lines = [
        f"[{s['check']}] {s['what']} ({s['why']})",
        f"    chat:     {store.chat_label(s['chat_row_id'], show_names)}",
        f"    when:     {when(s['timestamp_ms'])}",
        f"    sent by:  {'you' if s['sent_by_you'] else 'the other side'}"
        + ("  (it never went out; look for a red ! or a clock)" if s["never_sent"] else ""),
        f"    progress: about {s['bar_position']:.1f}% on the \"Preparing\" bar",
    ]
    if context:
        lines.append("    around it in that chat:")
        for c in store.context(s["chat_row_id"], s["timestamp_ms"], context):
            mark = "  <-- this one" if c["message_id"] == s["message_id"] else ""
            size = "no text" if c["text_length"] is None else f"{c['text_length']} chars"
            who = "you " if c["sent_by_you"] else "them"
            lines.append(f"      {when(c['timestamp_ms'])}  {who}  {c['kind']:<16} {size}{mark}")
    return lines


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_scan(store: Store, args) -> int:
    found = store.suspects()
    if args.json:
        print(json.dumps({"total_messages": store.total, "media_rows": store.media,
                          "suspects": found}, indent=2))
        return 1 if found else 0
    print(f"{store.total:,} messages and {store.media:,} media items checked.")
    if not found:
        print("No known export-breaking messages found.")
        print("If the transfer still stops at a fixed percentage, try the "
              "'locate' command to narrow down where.")
        return 0
    print(f"{len(found)} message(s) to look at:\n")
    for s in found:
        print("\n".join(describe(store, s, args.show_names, args.context)), end="\n\n")
    print("Next: open that chat in WhatsApp, jump to the date (menu > Search > "
          "calendar icon), delete the message for yourself, then run Move to iOS again.")
    if not args.show_names:
        print("Phone numbers and group names are hidden. Add --show-names to see them.")
    return 1


def cmd_locate(store: Store, args) -> int:
    pct = args.percent
    if not 0 <= pct <= 100:
        raise DoctorError("--percent must be between 0 and 100")
    if args.slack < 0:
        raise DoctorError("--slack cannot be negative")
    if store.total == 0:
        raise DoctorError("the database has no messages")
    low, high = max(0.0, pct - args.slack), min(100.0, pct + 1)
    finish = store.finish_percent()
    d = store.denominator
    first = store.id_at_rank(int(low / 100 * d))
    last = store.id_at_rank(int(high / 100 * d) - 1)
    inside = [s for s in store.suspects() if first <= s["message_id"] <= last]
    count = store.rank(last) - store.rank(first) + 1
    result = {
        "stopped_at_percent": pct, "window_percent": [low, high],
        "first_message_id": first, "last_message_id": last,
        "from": when(store.timestamp(first)), "to": when(store.timestamp(last)),
        "messages_in_window": count, "bar_finishes_at_percent": round(finish, 1),
        "suspects_in_window": inside,
    }
    if args.json:
        print(json.dumps(result, indent=2))
        return 1 if inside else 0
    print(f"The bar is messages done out of messages + media: "
          f"{store.total:,} + {store.media:,} = {d:,}.")
    if pct >= int(finish):
        print(f"Note: on this database the bar reaches about {finish:.0f}% when the last "
              f"message is done and then jumps to complete, so stopping there is normal.")
    print(f"A stop at {pct:g}% points to messages between {low:g}% and {high:g}%:")
    print(f"    from {result['from']}")
    print(f"    to   {result['to']}")
    print(f"    {count:,} messages (ids {first} to {last})")
    if inside:
        print(f"\n{len(inside)} known problem message(s) fall inside that range:\n")
        for s in inside:
            print("\n".join(describe(store, s, args.show_names, 0)), end="\n\n")
        return 1
    print("\nNo known problem message falls inside that range. Run 'scan' to see "
          "any outside it.")
    return 0


def cmd_stats(store: Store, args) -> int:
    lo, hi = store.con.execute(
        f"SELECT MIN(timestamp), MAX(timestamp) FROM {store.src} "
        f"WHERE timestamp > 100000000000").fetchone()
    chats = store._one(f"SELECT COUNT(DISTINCT chat_row_id) FROM {store.src}")
    data = {
        "messages": store.total, "media_rows": store.media, "chats": chats,
        "oldest": when(lo), "newest": when(hi),
        "bar_finishes_at_percent": round(store.finish_percent(), 1),
        "reading_from": store.src,
    }
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(f"messages:      {store.total:,}")
    print(f"media items:   {store.media:,}")
    print(f"chats:         {chats:,}")
    print(f"oldest:        {data['oldest']}")
    print(f"newest:        {data['newest']}")
    print(f"bar finishes:  about {store.finish_percent():.0f}% is the last message; "
          f"it then jumps to complete")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wa_migration_doctor",
        description="Find the message that breaks WhatsApp's Move chats to iOS export.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("database", help="decrypted msgstore.db")
        p.add_argument("--json", action="store_true", help="print machine-readable output")

    p = sub.add_parser("scan", help="list messages known to break the export")
    common(p)
    p.add_argument("--show-names", action="store_true",
                   help="show full phone numbers and group names (hidden by default)")
    p.add_argument("--context", type=int, default=3, metavar="N",
                   help="messages to show before and after each hit (default 3, 0 to hide)")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("locate", help="turn the percentage where it stopped into a date range")
    common(p)
    p.add_argument("--percent", type=float, required=True,
                   help="the percentage shown when Preparing stopped")
    p.add_argument("--slack", type=float, default=DEFAULT_SLACK,
                   help=f"how far below that percentage to look (default {DEFAULT_SLACK})")
    p.add_argument("--show-names", action="store_true",
                   help="show full phone numbers and group names")
    p.set_defaults(func=cmd_locate)

    p = sub.add_parser("stats", help="show totals for the database")
    common(p)
    p.set_defaults(func=cmd_stats)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        con = open_readonly(args.database)
        try:
            return args.func(Store(con), args)
        finally:
            con.close()
    except DoctorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except sqlite3.DatabaseError as exc:
        print(f"error: could not read the database ({exc})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
