# Price lists and discount thresholds

Schedules A and B of the International Billing Terms, as Sales maintains them.

`price-list-eur.csv` and `price-list-gbp.csv` hold every price there has ever
been in each currency: the suite, the price per completed trial, and the
moment from which it applies. A price applies until the next one for the same
suite starts. Both lists were agreed in October 2025, before the first order
form was signed, and they change on the same dates as the US dollar list:
agentic browsing went on sale on 1 December 2025 and long-horizon SWE went up
on 15 January 2026. The US dollar list is not repeated here; it is the list
in the control plane.

`discount-tiers.csv` holds the volume discount thresholds for all three
currencies. The US dollar rows are the tiers the control plane has today.

The numbers were chosen by Sales to be round in each currency. They are not
conversions of one another and must not be treated as such.
