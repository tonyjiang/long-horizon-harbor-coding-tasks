# The identity directory export

Customers' people sign in to our SDK and command-line client through the
identity directory we federate with their own. The control plane has never
looked at who was signed in; the gateway in front of it has always logged it
(`docs/ops/gateway-log.md`). `var/evidence/directory-export.csv` is the
directory's own export of every identity it has held for our customers'
organisations, taken on 28 February 2026.

One row is one identity.

| Column | Meaning |
|---|---|
| `user_id` | The directory's id for the identity. This is what the gateway logs. |
| `email` | The address the identity signs in with, exactly as the customer's administrator typed it. |
| `display_name` | The name shown for the identity. |
| `org_id` | The organisation the identity belongs to. Order Forms name the same ids. |
| `org_name` | The organisation's registered name. |
| `capacity` | `employee`, `contractor` or `service`. |
| `joined` | The first day the identity existed. |
| `left` | The last day it existed, or empty if it still does. |

Things to know before relying on it:

Addresses are as typed. Administrators capitalise them as they please and
some organisations give everyone a sub-address. The directory does not
normalise anything.

An identity is not always a person. Organisations create service identities
for build systems and schedulers, and those sign in like anyone else. Their
capacity is `service`.

A person is not always one identity. When somebody leaves an organisation
and later returns, the directory gives them a new identity, with a new
`user_id` and the same address, and keeps the old one with its `left` date.

`capacity` says how the person is engaged by their organisation. It says
nothing about what they are authorised to do on a AgentGym account; that is
Schedule A's business.

An organisation here is the customer's legal entity. Two companies of one
group that each signed an Order Form are two organisations, even when they
share a mail domain.
