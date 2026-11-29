# Treasury rate sheet

`fx-rates.csv` is the sheet Treasury sends Finance each month. It is the only
source of exchange rates for the books. There is one row per month and
currency.

| Column | Meaning |
|---|---|
| `month` | The calendar month the row is for. |
| `base`, `quote` | The pair, as our bank quotes it. One unit of `base` is worth `rate` units of `quote`. |
| `booking_rate` | Fixed on the first business day of the month. It is the rate for anything dated in that month. |
| `average_rate` | The average for the month, published once the month is over. Empty until then. |

The bank quotes the euro against the dollar (`EUR,USD`: dollars for one euro)
and the dollar against sterling (`USD,GBP`: pounds for one dollar). Treasury
passes the rates on as quoted and so do we: they are stored and shown as they
stand in the sheet, four decimal places, in the direction the sheet gives.

To turn an amount into dollars, multiply by the rate when the currency is the
`base` of its row, and divide by the rate when it is the `quote`. To turn
dollars into the currency, do the opposite. Work with the rate as quoted; do
not invert it and round the result first, because the inverse of a
four-place rate is not a four-place rate.

So with the February 2026 booking rates, EUR 100.00 is 100.00 x 1.1850 =
USD 118.50, and GBP 100.00 is 100.00 / 0.7300 = USD 136.99.

The sheet in this folder is the one Treasury sent on the morning of 1 March
2026. February's averages are in it; March has only its booking rates so far.

Which rate applies to what is decided in `docs/decisions/` (0008 and what
amends it), not here.
