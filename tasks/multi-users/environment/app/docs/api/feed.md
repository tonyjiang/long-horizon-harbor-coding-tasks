# Customer API: the event feed, per member

`GET /v1/events` and `POST /v1/events/ack` keep their paths, bodies and
answers. What changes is whose place they keep: each member has a cursor of
their own (decision 0018). Both routes are open to every role.

## GET /v1/events

Query parameters as today: `since` (an integer, 0 or more), `limit` and the
page `cursor`.

The events listed are the account's customer-visible evaluation events, and
for an engineer only those of evaluations the engineer ordered (decision
0009). With `since`, they are the events with an id greater than `since`.
Without `since` and without a page `cursor`, they start after the calling
member's cursor. `since=0` reads from the start. A page `cursor` carries its
own position, as today.

## POST /v1/events/ack

Body: `{"event_id": <integer>}`. Moves the calling member's cursor to
`event_id` if that is further than where it is, and leaves it where it is
otherwise. Nobody else's cursor moves. Answers 200 with the caller's cursor
as it now stands:

```json
{"events_cursor": 14530}
```

A negative `event_id`, or one greater than the id of the newest event there
is, is a 400 `invalid_event`, as today. Any id up to the newest event may be
acknowledged, whoever's evaluation it is about.

## GET /v1/account

`events_cursor` is the calling member's cursor.

## Admin account routes

`events_cursor` on an account object of `/v1/admin` is the cursor of the
member who is the owner now.

## Where cursors start

At the upgrade, each member's cursor is the account's cursor as it was,
except that a member holding a key that came from a merged account starts at
that merged account's cursor (decision 0018). A member added afterwards
starts at 0. A member who leaves and comes back keeps their cursor.
