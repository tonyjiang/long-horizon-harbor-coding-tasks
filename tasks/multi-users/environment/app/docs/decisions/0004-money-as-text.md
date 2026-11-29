# 0004: Money is decimal text

Date: 2025-09-30
Status: accepted

## Context

SQLite has no decimal type. A float cannot hold 0.10 exactly, and the first
invoice that was a cent out would cost us more in trust than any amount of
engineering time.

## Decision

Dollar amounts are `Decimal` in Python and text with two decimal places in
the database (`'12.50'`). Hourly prices are text with four decimal places
(`'1.0060'`). The API returns both as strings. Floats are refused.

Arithmetic on money inside SQL goes through the `usd_*` functions that
`plentiful.money` registers on the connection. Every one of them rounds half
up to the cent. In particular `usd_hourly(seconds, usd_per_hour)` is seconds
times the hourly price divided by 3600, rounded half up to the cent, and it
is applied once per job, not once per instance.

## Consequences

Sums of rounded figures are sums of rounded figures: a month's cost is the
total of its jobs' costs, each already rounded, and will not always equal the
unrounded total rounded once. We prefer that to figures that do not add up on
a page.
