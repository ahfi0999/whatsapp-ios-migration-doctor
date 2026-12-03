# WhatsApp iOS Migration Doctor

[![tests](https://github.com/ahfi0999/whatsapp-ios-migration-doctor/actions/workflows/tests.yml/badge.svg)](https://github.com/ahfi0999/whatsapp-ios-migration-doctor/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)

Find the message that makes WhatsApp's **Move chats to iOS** fail with
"An unknown error occurred".

When you move from Android to iPhone, WhatsApp first converts your chat history
on the Android phone. That is the "Preparing…" screen. If one message in your
history is malformed, the conversion stops at the same percentage every time and
shows only an unknown error. Rebooting, reinstalling and restoring from backup do
not help, because the bad message comes back with the rest of your history.

This tool reads a decrypted copy of your message database, points at the message
responsible, and tells you where to find it in WhatsApp so you can delete it.

It is read-only, runs offline, needs only Python, and hides phone numbers, group
names and message text unless you ask for them.

## Is this your problem?

It probably is if all of these are true:

- The transfer stops on the **Preparing** screen, not later.
- It stops at the **same percentage** on every attempt.
- The message is "An unknown error occurred. Please try again later."

If it stops at a different point each time, or fails after Preparing has finished,
the cause is something else (connection, storage, the iPhone side).

## Quick start

You need a computer with [Python 3.9+](https://www.python.org/downloads/) and
[adb](https://developer.android.com/tools/adb), and USB debugging switched on in
the phone's Developer options.

Get the tool with `git clone https://github.com/ahfi0999/whatsapp-ios-migration-doctor.git`,
or use the green **Code** button → *Download ZIP*. It is a single file,
`wa_migration_doctor.py`, with nothing to install.

**1. Make a backup you hold the key to.**
In WhatsApp: Settings → Chats → Chat backup → End-to-end encrypted backup → Turn on
→ *Use 64-digit encryption key instead*. Write the key down. Then tap **Back up**.

**2. Copy the backup file to the computer.**

```
adb pull /sdcard/Android/media/com.whatsapp/WhatsApp/Databases/msgstore.db.crypt15
```

**3. Decrypt it** with [wa-crypt-tools](https://github.com/ElDavoo/wa-crypt-tools),
using your key in lowercase with no spaces:

```
pip install wa-crypt-tools
wadecrypt YOUR64DIGITKEY msgstore.db.crypt15 msgstore.db
```

**4. Scan it.**

```
python wa_migration_doctor.py scan msgstore.db --show-names
```

**5. Delete what it finds.** Open that chat in WhatsApp, use the menu → Search →
calendar icon to jump to the date, long-press the message and choose
*Delete for me*. Then run Move to iOS again.

**6. Clean up.** Delete `msgstore.db` from the computer when you are done. It is
your whole chat history in readable form.

## What the output looks like

This is the real output for the made-up database used by the tests, run with
`--context 1`:

```
100 messages and 25 media items checked.
2 message(s) to look at:

[empty-text] text message with no text stored (known to stop the export)
    chat:     group chat #2
    when:     15 Jan 2024, 03:43 AM
    sent by:  you  (it never went out; look for a red ! or a clock)
    progress: about 48.8% on the "Preparing" bar
    around it in that chat:
      12 Jan 2024, 03:43 AM  them  text             10 chars
      15 Jan 2024, 03:43 AM  you   text             no text  <-- this one
      18 Jan 2024, 03:43 AM  them  photo            no text

[literal-null] text message whose text is the word "null" (reported next to broken messages; delete it if it follows one)
    chat:     +12******122
    when:     16 Jan 2024, 03:43 AM
    sent by:  the other side
    progress: about 49.6% on the "Preparing" bar
    ...
```

Times are shown in your computer's time zone.

## Commands

| Command | What it does |
|---|---|
| `scan msgstore.db` | Lists messages known to break the export, with the chat, the time and what surrounds them. |
| `locate msgstore.db --percent 54` | Turns the percentage where Preparing stopped into a date range, and lists any problem message inside it. |
| `stats msgstore.db` | Shows totals and the percentage at which the bar is expected to finish. |

Useful options: `--show-names` reveals phone numbers and group names,
`--context N` sets how many surrounding messages to list, and `--json` prints
machine-readable output. `scan` and `locate` exit with status 1 when they find
something, 0 when they do not, and 2 on an error.

## What it checks

| Check | Meaning | Confidence |
|---|---|---|
| `empty-text` | A text message with no text stored. Usually something you sent that never went out. | This is what broke the export in the case this tool came from, and in other public reports of the same error. |
| `literal-null` | A text message whose text is the word `null`. | Reported sitting next to a broken message. Delete it if it directly follows an `empty-text` hit. |

The list is deliberately short. Every check here is tied to a confirmed failure.
If your transfer fails and `scan` finds nothing, `locate` still narrows the search
to a few days of history.

## How the progress bar really works

The percentage on the Preparing screen is **not** "messages done out of all
messages". On the version tested it behaved as:

```
percent shown = messages converted / (messages + media items)
```

Three consequences are worth knowing:

- **The percentage points to a later date than you would guess.** With a lot of
  media, "54%" can mean about 62% of the way through your messages. Mapping the
  number straight onto your history sends you to the wrong month.
- **The number can run ahead of the failing message.** Work is handed to several
  workers in chunks, so the bar was seen to stop up to about three points above
  the message that actually failed. `locate` allows for that with `--slack`.
- **It never climbs smoothly to 100.** When the last message is converted the bar
  sits at `messages / (messages + media)` and then jumps to complete. A stop there
  followed by the hand-over to Move to iOS is success, not failure.

`tools/watch_progress.sh` records the percentage second by second during a run if
you want to check this on your own phone.

## Things that did not help

Recorded so you can skip them: clearing WhatsApp's cache, rebooting, reinstalling
WhatsApp and restoring from Google Drive, unfollowing channels (their posts stay
in the database), and deleting chats that merely looked unusual.

## Privacy and safety

- The database is opened read-only. The tests check that the file is unchanged
  after every command.
- Nothing is uploaded. The tool uses only the Python standard library and makes no
  network connections.
- Message text is never printed. Phone numbers and group names are masked unless
  you pass `--show-names`.
- The decrypted `msgstore.db` and your 64-digit key are sensitive. Keep them off
  shared machines, never commit them (the `.gitignore` here blocks the usual file
  names), and delete the decrypted file afterwards.
- Encrypted backup stays switched on after step 1. Keep the key, or turn the
  feature off again in WhatsApp once your move is finished.

## Limitations

- Confirmed on one real history: WhatsApp for Android 2.26.46.82 on Android 16,
  December 2026, about 400,000 messages. WhatsApp changes its database and its
  exporter without notice, so the checks and the progress formula may stop
  matching future versions.
- It only reads the current database layout (a `message` table). Very old backups
  use a different one.
- It finds the message; it does not delete it. Deleting has to be done in
  WhatsApp so the app's own records stay consistent.
- It does not help with failures that happen after Preparing has finished.

## Running the tests

```
python -m unittest discover -s tests
```

The tests build a small made-up database. No real chat data is in this repository.
They run automatically on Linux, macOS and Windows for every change.

## Credits

- Decryption is done by [wa-crypt-tools](https://github.com/ElDavoo/wa-crypt-tools).
- The investigation and the code were done with the help of an AI coding assistant.
  The story, including the wrong turns, is in [docs/case-study.md](docs/case-study.md).

This project is not affiliated with WhatsApp, Meta or Apple.

## License

MIT. See [LICENSE](LICENSE).
