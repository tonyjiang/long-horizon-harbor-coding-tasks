# The key register and the support tickets

Two files ops kept by hand between November 2025 and February 2026. Neither
is a system of record. Decision 0014 says what each may be used for.

## `var/evidence/key-register.csv`

One row for every key ops created by hand: the key of each account opened by
hand, and every key issued to replace another. Keys that the control plane
created itself when a customer signed up are not in it unless they were
later replaced, in which case they appear only in the `replaces` column of
the key that replaced them.

| Column | Meaning |
|---|---|
| `key_fp` | Fingerprint of the key, as the gateway logs it. |
| `account_id` | The account the key was set on. |
| `issued_on` | The day it was issued. |
| `handed_to` | The address of the person the key was given to, as whoever was on shift typed it. Empty when nobody wrote it down, and always empty for the replacement of a customer's own account key, which is handed to nobody in particular. |
| `replaces` | Fingerprint of the key this one replaced on the same account, if it replaced one. The old key stopped working at that moment. |
| `note` | Free text. |

A key replaced by another belonged to the same account as its replacement.

## `var/evidence/support-tickets.jsonl`

One JSON object per ticket: `id`, `opened` (a day), `from` (the address the
ticket came from, as it arrived), `account_id` (the account ops filed it
under), `subject`, `body` (what the customer wrote) and `resolution` (what
ops wrote back). A ticket that ended in a credit grant also has
`credit_grant_id`, the id of the grant in the control plane.

Tickets are filed under whichever account the person on shift thought fit,
which for customers with accounts opened by hand is not always the same one.
They record what customers asked for and what ops said they did. They do not
record what was agreed in a Schedule.
