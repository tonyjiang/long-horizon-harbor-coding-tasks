# AgentGym bills in multiple currencies

Upgrade the control plane in `/app` to bill customers in USD, EUR or GBP while keeping AgentGym's books in USD. Repair three months of manual billing and replace the paid/unpaid shortcut with receipts, partial settlement, corrections and reversals.

## Billing and compatibility

- Use the order forms in `docs/contracts/` for each account's currency and effective dates. Default to USD. Install the price lists and discount tiers in `docs/pricing/` and Treasury's rate sheet in `docs/finance/`. Support administering currencies, prices, tiers, rates and account currency history, including atomic FX imports and dry runs.
- Quote in the customer's currency. Bill each delivery month in its currency using the price effective at submission. Apply that currency's tiers. Round discounts and converted credit to cents: USD half up, EUR half even, GBP down. Draw only same-currency credit. On a valid currency change, release and rebuild affected drafts, convert eligible remaining grants at the effective month's booking rates, retain grant lineage and emit the prescribed event and owner email.
- Keep existing API and CLI names, fields, columns, ordering and dollar behavior, including legacy `_usd` names. Show currency on customer amounts. Keep costs in USD. A clean seed must reproduce legacy totals and public values, including the exact IDs of existing USD suite prices.

## Production migration

- Ship migrations after 0009. Repeated upgrade is a no-op. On an always-USD database, downgrade restores legacy schema and data, including later dollar activity. Upgrade must work again.
- Repair the var directory passed to the app. Use order forms for currency, sent invoice files for headers, lines, charges and evaluation breakdowns (even on void invoices), credit notes for grants, and bank statements for historical payments per decision 0013. Preserve invoices as sent, including mistakes. Reprice unsent charges, rebuild drafts in place, map temporary suite aliases to real suites and combine their costs. Preserve existing events, emails, exports, evidence and clock. Emit no migration notifications.
- Without a Collections handover, bootstrap each nonzero paid invoice once with synthetic cash. With `var/collections-history/`, replace payment history only for manifest invoices. Deduplicate overlapping bank and remittance files, replay events in sequence, resolve allocation references and persist normalized retry keys. Reject conflicting or invalid evidence atomically. Preserve invoice identities, sent amounts and historical timestamps as specified in 0016.

## Cash and reporting

- Import receipts atomically by bank account and transaction ID. Validate customer, currency, amount and date. Identical overlaps are duplicates. Dry runs persist nothing. Import errors identify the offending 1-based data row, excluding the header, including conflicts with stored receipts.
- Allocate unapplied cash to issued invoices of the same customer and currency without exceeding either balance. Preserve request order. Allocate and unapply share a per-receipt retry key: identical retries return original entries, conflicting reuse fails, rejected requests reserve nothing. Unapply accepts distinct positive JSON integers in a nonempty list. Strings, booleans and other malformed IDs return 400, unknown IDs 404, and ownership or activity conflicts 409.
- Append exact inverses on correction or reversal. Unapply restores usable cash. Bank reversal cancels the receipt and its still-active allocations. Enforce chronology, atomicity and replay safety. Update paid/outstanding amounts, payment metadata, events and receivables on each transition. Preserve invoice lines and credit. Keep legacy pay working through synthetic receipts.
- Derive USD books from original amounts and Treasury's quoted rate direction. Use delivery-month averages for unissued revenue and issue-month booking rates for issued invoices, with documented fallbacks. Allocate remaining invoice and receipt carrying values proportionally, round USD half up, and take the residual on final settlement. Report signed realised FX in the entry month. Preserve journal-v1. Balance journal-v2 with original-currency amounts and FX pairs. Statements, margin, revenue, receivables and journals must agree across month ends, restarts and rate edits.

## Interfaces and verification

Add decision 0017's durable month-end close packs: snapshot books and cash, revalue remaining foreign invoice/receipt balances, reverse the prior close's revaluations, and chain canonical digests. Preview/commit/reopen and historical reads must survive restarts, reject stale source chains atomically, preserve immutable revisions and replay keys, and rebuild dependent months after reopening. Implement its API, CLI and close-pack schema.

Implement the API and CLI contracts in `docs/api/`, including authentication, filters, pagination, status codes, JSON shapes and export formats. Validate outputs against the schemas in `plentiful/schemas/` and `docs/finance/`. Decisions 0006–0017 govern the details; later decisions supersede earlier ones. Collections worksheets in `docs/finance/collections/` are examples.

Grading drives the API and CLI on fresh seeded and production copies, with and without the handover. Use `var/now` as the clock. A pristine production copy is at `/opt/plentiful/app-data-snapshot.tar.gz`. Keep the public tests green and extend them; finish background processes before exiting.
