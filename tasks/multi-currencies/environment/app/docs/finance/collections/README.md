# Collections handover

The worksheets here are a small annotated bank-feed example, not additional
payments to apply during the production upgrade. The operator will import new
feeds through the API or CLI, then allocate with explicit remittances.

The sample February transfers are deliberately split across overlapping files.
The same transaction in another file is the same money. References are free
text and may mention several invoices or none. `account_id` is Collections'
annotation, not an account inferred from text. Reversal dates can be months
after receipt. Preserve enough state to explain each month after a restart.

Do not import the old `var/bank/` files as new cash during upgrade: 0013 already
used them to repair invoice history, and 0014 bootstraps synthetic settlements.
