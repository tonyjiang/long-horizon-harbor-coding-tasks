# 0016: Seats are counted at midnight and by the month's own days

Date: 2026-02-28
Status: accepted. Amends 0015. Amended by 0019.

## Context

Finance ran March's seats for three customers by hand against 0015 and took
the figures to the customers' finance teams before the first invoice. Two
rules did not survive.

Counting a seat on any day a role was held at any moment means a member added
at 23:59 pays for the whole day, and so does one removed at 00:01. A role
change in the afternoon charges the day at the dearer role even if the
change was down. Customers' finance teams asked for a rule they could check
against their own Schedules without the time of day, and legal pointed out
that Schedule A only ever speaks of whole days.

Thirty-day months were a habit of the old billing system. Clause 9.2 of the
Addendum charges a seat for the days of the Month on which it is held, and
the customers read "the Month" as the month in question: a seat held for 15
days of March is 15/31 of the price, not 15/30.

## Decision

This record supersedes the corresponding sentences of 0015. Everything else
in 0015 stands.

**A seat-day is decided at 00:00 UTC.** A member has a seat-day in a role on
a day if, at 00:00:00Z at the start of that day, they held that role: an
entry for it was in force at that moment, its `from` at or before it and its
`to` after it or null. What happens later in the day does not matter to that
day. So:

- A member added, or a role that starts, at any time after 00:00:00Z on a
  day has its first seat-day on the next day. A role that starts at exactly
  00:00:00Z, as every Schedule A line does, counts from that day.
- A member removed, or a role that ends, at any time after 00:00:00Z on a day
  still has that day as a seat-day and none after it. A role whose `to` is
  exactly 00:00:00Z of a day, as a Schedule line's last day gives, does not
  count on that day: a line ending on 28 February has no seat-day on 1 March.
- A role change during a day charges that day in the role held at 00:00:00Z
  and the following days in the new role. When ownership is transferred at
  noon, the former owner's day is free and they are charged as an engineer
  from the next day; the new owner's day is charged in the role they held at
  00:00:00Z, and nothing is charged for them from the next day.
- A member added and removed again on the same day, after 00:00:00Z, has no
  seat-day.

There is at most one seat-day per member per day, since a member holds one
role at a moment. This replaces "at any moment" and "the role with the
higher price" in 0015.

**A seat-day is priced by the month's own days.** One seat-day costs the
monthly price divided by the number of days in that calendar month: 31 for
March, 30 for April. A line's amount is the monthly price times the line's
total seat-days, divided by the days in the month, in `Decimal`, multiplying
before dividing, rounded half up to the cent, once for the line as 0015 says.
A member who holds a seat on every day of a month has exactly as many
seat-days as the month has days and pays the monthly price. This replaces
"one thirtieth" and the limit of thirty seat-days in 0015.

## Consequences

In a 30-day month the two divisors agree; in March they do not. A billing
contact whose Schedule line starts on 2 March has 30 seat-days in March and
is charged 12.00 × 30 / 31 = 11.61, where 0015 would have charged 12.00.

Rounding once per line rather than once per member can differ by a cent or
two: three engineers with 3 seat-days each in March make one line of 9
seat-days, 39.00 × 9 / 31 = 11.32, where three rounded shares would add up
to 11.31.
