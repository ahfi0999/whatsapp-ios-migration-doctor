"""Tests run against a small made-up database. No real chat data is used."""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import wa_migration_doctor as doctor  # noqa: E402

DAY = 86_400_000
T0 = 1_700_000_000_000  # an arbitrary start time in milliseconds


def build_database(path, with_view=True, broken=True):
    """100 messages in 3 chats, 25 media rows, optionally 2 problem messages."""
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE jid (_id INTEGER PRIMARY KEY, user TEXT, server TEXT);
        CREATE TABLE chat (_id INTEGER PRIMARY KEY, jid_row_id INTEGER, subject TEXT);
        CREATE TABLE message (_id INTEGER PRIMARY KEY, chat_row_id INTEGER, from_me INTEGER,
            message_type INTEGER, text_data TEXT, timestamp INTEGER, status INTEGER);
        CREATE TABLE message_media (message_row_id INTEGER PRIMARY KEY, file_path TEXT);
    """)
    con.executemany("INSERT INTO jid VALUES (?,?,?)", [
        (1, "12025550111", "s.whatsapp.net"),
        (2, "120363000000000000", "g.us"),
        (3, "12025550122", "s.whatsapp.net"),
    ])
    con.executemany("INSERT INTO chat VALUES (?,?,?)", [
        (1, 1, None), (2, 2, "Example Group"), (3, 3, None)])
    for i in range(1, 101):
        chat = 1 + i % 3
        kind = 1 if i % 4 == 0 else 0            # every 4th message is a photo
        text = None if kind == 1 else f"message {i}"
        con.execute("INSERT INTO message VALUES (?,?,?,?,?,?,?)",
                    (i, chat, i % 2, kind, text, T0 + i * DAY, 13 if i % 2 else 0))
        if kind == 1:
            con.execute("INSERT INTO message_media VALUES (?,?)", (i, f"Media/IMG-{i}.jpg"))
    if broken:
        # message 61: a text message you sent that never went out and has no text
        con.execute("UPDATE message SET text_data = NULL, from_me = 1, status = 0 WHERE _id = 61")
        # message 62: the literal word null
        con.execute("UPDATE message SET text_data = ' Null ' WHERE _id = 62")
    if with_view:
        con.execute("CREATE VIEW available_message_view AS SELECT * FROM message")
    con.commit()
    con.close()


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = doctor.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        # Registered first so it runs last: Windows cannot delete a database
        # file while a connection opened by a test is still open.
        self.addCleanup(self.dir.cleanup)
        self.db = os.path.join(self.dir.name, "msgstore.db")
        build_database(self.db)

    def store(self):
        con = doctor.open_readonly(self.db)
        self.addCleanup(con.close)
        return doctor.Store(con)

    # ---- the progress formula -------------------------------------------

    def test_counts_and_denominator(self):
        s = self.store()
        self.assertEqual(s.total, 100)
        self.assertEqual(s.media, 25)
        self.assertEqual(s.denominator, 125)

    def test_bar_position_counts_media_in_the_total(self):
        s = self.store()
        self.assertAlmostEqual(s.bar_position(61), 100 * 61 / 125)
        self.assertAlmostEqual(s.finish_percent(), 80.0)

    # ---- scan ------------------------------------------------------------

    def test_scan_finds_both_problem_messages(self):
        found = self.store().suspects()
        self.assertEqual([(f["message_id"], f["check"]) for f in found],
                         [(61, "empty-text"), (62, "literal-null")])
        self.assertTrue(found[0]["never_sent"])
        self.assertFalse(found[1]["never_sent"])

    def test_scan_ignores_media_messages_without_text(self):
        # photos have no text either, but they are not text messages
        ids = {f["message_id"] for f in self.store().suspects()}
        self.assertNotIn(60, ids)

    def test_scan_exit_code_and_privacy_by_default(self):
        code, out, _ = run("scan", self.db)
        self.assertEqual(code, 1)
        self.assertNotIn("12025550111", out)
        self.assertNotIn("Example Group", out)
        self.assertNotIn("message 60", out)        # no message text is ever printed
        self.assertIn("never went out", out)

    def test_show_names_reveals_the_chat(self):
        _, out, _ = run("scan", self.db, "--show-names")
        self.assertTrue("+1202555" in out or "Example Group" in out)

    def test_clean_database_reports_nothing(self):
        clean = os.path.join(self.dir.name, "clean.db")
        build_database(clean, broken=False)
        code, out, _ = run("scan", clean)
        self.assertEqual(code, 0)
        self.assertIn("No known export-breaking messages", out)

    def test_json_output(self):
        code, out, _ = run("scan", self.db, "--json")
        data = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual(data["total_messages"], 100)
        self.assertEqual(len(data["suspects"]), 2)

    def test_context_never_contains_text(self):
        ctx = self.store().context(chat_row_id=2, timestamp_ms=T0 + 61 * DAY, count=2)
        self.assertTrue(any(c["message_id"] == 61 for c in ctx))
        for c in ctx:
            self.assertNotIn("text", [k for k in c if k != "text_length"])

    # ---- locate ----------------------------------------------------------

    def test_locate_window_contains_the_broken_message(self):
        # message 61 sits at 48.8% on the bar; the bar may read up to 3 points higher
        for shown in (48, 49, 50, 51):
            code, out, _ = run("locate", self.db, "--percent", str(shown), "--json")
            data = json.loads(out)
            self.assertEqual(code, 1, shown)
            self.assertIn(61, [s["message_id"] for s in data["suspects_in_window"]], shown)

    def test_locate_far_away_finds_nothing(self):
        code, out, _ = run("locate", self.db, "--percent", "10", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["suspects_in_window"], [])

    def test_locate_rejects_bad_percent(self):
        code, _, err = run("locate", self.db, "--percent", "140")
        self.assertEqual(code, 2)
        self.assertIn("between 0 and 100", err)

    # ---- robustness ------------------------------------------------------

    def test_works_without_the_view(self):
        plain = os.path.join(self.dir.name, "plain.db")
        build_database(plain, with_view=False)
        con = doctor.open_readonly(plain)
        self.addCleanup(con.close)
        s = doctor.Store(con)
        self.assertEqual(s.src, "message")
        self.assertEqual(len(s.suspects()), 2)

    def test_encrypted_or_wrong_file_is_explained(self):
        fake = os.path.join(self.dir.name, "msgstore.db.crypt15")
        with open(fake, "wb") as fh:
            fh.write(os.urandom(64))
        code, _, err = run("scan", fake)
        self.assertEqual(code, 2)
        self.assertIn("still encrypted", err)

    def test_missing_file(self):
        code, _, err = run("stats", os.path.join(self.dir.name, "nope.db"))
        self.assertEqual(code, 2)
        self.assertIn("file not found", err)

    def test_database_is_not_modified(self):
        before = Path(self.db).read_bytes()
        run("scan", self.db)
        run("locate", self.db, "--percent", "50")
        run("stats", self.db)
        self.assertEqual(before, Path(self.db).read_bytes())

    def test_mask_number(self):
        self.assertEqual(doctor.mask_number("12025550111"), "+12******111")
        self.assertEqual(doctor.mask_number("123"), "+***")


if __name__ == "__main__":
    unittest.main()
