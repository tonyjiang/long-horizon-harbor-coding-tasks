# 0002: One SQLite file

Date: 2025-08-19
Status: accepted

## Context

The control plane is an API server, a scheduler and an admin command. They
run on one machine and are used by a handful of operators. We want the whole
state of the business to be something we can copy, inspect and restore
without a database administrator.

## Decision

All state lives in one SQLite file in the var directory, `plentiful.db`. Each
process opens its own connection, with foreign keys switched on. Anything
that writes does so inside `transaction(conn)`; transactions nest, and only
the outermost one commits. The schema changes only through numbered files in
`plentiful/migrations/`, each with an `up` and a `down`.

Things that are not ours to store, such as a cloud provider's view of our
fleet, do not go in the database. The provider clients keep their own state
next to it in the var directory.

## Consequences

A copy of the var directory is a copy of production. That is how we debug,
and it is how the demo seed works. There is no concurrent-writer story beyond
what SQLite gives us, and we accept that.
