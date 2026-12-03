# Case study: one unsent message that blocked a 400,000-message migration

This is how the problem behind this tool was found. It is written up in full,
wrong turns included, because the wrong turns are where the useful lessons are.
All names, numbers and message contents have been left out.

## The symptom

Moving WhatsApp from an Android phone to a new iPhone with Apple's Move to iOS
app. On the Android side, WhatsApp's "Preparing…" screen stopped at 54% with
"An unknown error occurred. Please try again later." It stopped at 54% on every
attempt.

## Summary

| | |
|---|---|
| Cause | One text message with no text stored: a forward that was sent in May 2025 and never went out. |
| Fix | Delete that one message in WhatsApp. |
| Time to find | About ten hours. With the right check first, a few minutes. |
| History size | About 400,000 messages and 63,000 media items. |

## What was ruled out first

With the phone connected over USB debugging, the system side was checked and
cleared: 145 GB of free storage, current app versions, no crash, no low-memory
kill, battery optimisation already off, no permission denials. WhatsApp's own
process stayed alive through each attempt and stopped itself. Reinstalling
WhatsApp and restoring from Google Drive changed nothing, which fits a problem
that lives in the data and returns with it.

WhatsApp does not write the reason for the failure to the system log. It goes to
a private log that cannot be read without root.

## Making the data readable

The message database is encrypted with a key held by WhatsApp. Turning on
end-to-end encrypted backup with the 64-digit key option produces a backup the
user can decrypt. That file was copied over adb and decrypted with wa-crypt-tools.

From this point the answer was one query away. It took another seven hours.

## Wrong turn 1: reading the percentage as a position

The assumption was that 54% meant 54% of the way through the messages, which put
the failure in mid-February 2025. Every suspect in that fortnight was examined and
several were deleted: the only message of an unusual type, the largest contact
card in the history, business promotional messages in a newer format, and whole
promotional chats. None of it moved the failure.

The assumption was wrong. Recording the progress notification once a second
during a run, and matching the moment certain kinds of message first appeared
against their known positions, showed that the bar is

```
messages converted / (messages + media items)
```

With 63,000 media items, 54% on the bar was about 62% of the way through the
messages: four months later than the dates being searched.

## Wrong turn 2: hunting for the unusual

The search strategy was "find whatever is rare or first of its kind near the
failure point". A real history is full of such things. New fields and message
formats appear every time the app updates, and each one looks like a suspect.
Five were tested and five were innocent.

The broken message was not unusual in any of those ways. It was simply invalid: a
text message whose text was missing.

## Wrong turn 3: trusting the state of the phone

Several tests were read as "that was deleted and the failure did not move, so it
is ruled out" without checking what was on the phone at the time of the run.
Taking a fresh backup before a run and comparing it with the previous one showed
two surprises: unfollowing channels leaves all their posts in the database, and
on one occasion more had been cleared than assumed. Results were only trustworthy
once each run was paired with a backup of the exact state it ran against.

## The fix

The cause turned out to be a known one. Public reports of this error describe the
same failure and trace it to a text message with no text stored. Running that
check on the decrypted database returned exactly one message out of 331,000 still
on the phone. It was a forward that had never been sent.

Its position fitted the evidence. In that morning's backup it sat at 56.69% on the
bar, and that morning's runs had stopped at 56%. In the previous night's backup it
sat at 51.65% while the bar had stopped at 54%, which is the bar running slightly
ahead of the failing message because work is counted in chunks from parallel
workers.

The message was deleted in WhatsApp. The next run went to 91%, which is where the
bar sits when the last message is done, and handed over to Move to iOS. The
transfer completed.

## Lessons

1. **Check for a known cause before investigating.** A targeted search for the
   exact symptom would have found the answer before the first hour was up.
2. **Calibrate a progress bar before trusting it.** A percentage is only useful
   once you know what it is a percentage of.
3. **Look for what is invalid before what is unusual.** Missing required values
   are a far stronger signal than rarity.
4. **Pin down the state before every experiment.** A result means nothing if you
   cannot say exactly what was being tested.
5. **Write down what failed.** The list of things that did not help is as useful
   to the next person as the fix.

## Method notes

- Phone inspection: `adb shell dumpsys` for packages, activity, notifications and
  database statistics; `logcat` for process starts and stops.
- `dumpsys dbinfo com.whatsapp` lists the most recent SQL statements an app ran,
  without their values. It showed which tables the exporter was reading but not
  which rows.
- Decryption: wa-crypt-tools with the user's own key.
- Analysis: SQLite opened read-only from Python.
