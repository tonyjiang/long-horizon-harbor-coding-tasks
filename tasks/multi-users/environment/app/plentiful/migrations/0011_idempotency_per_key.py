"""Idempotency keys belong to the API key that sent them, not to the account.

A retry has to come from the same client to be recognised as one, and a
client is its API key. Rows written before this are put down to the key the
account has now, which is the key that wrote them. The table is rebuilt
because SQLite cannot change a UNIQUE constraint in place.
"""

BY_ACCOUNT = """
    CREATE TABLE api_idempotency_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        key TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        evaluation_id INTEGER NOT NULL REFERENCES evaluations(id),
        created_at TEXT NOT NULL,
        UNIQUE (account_id, key)
    )
"""

# api_key_sha256 is the SHA-256 of the API key, in hex: the key itself is a
# secret and is kept only on the account.
BY_API_KEY = """
    CREATE TABLE api_idempotency_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES accounts(id),
        api_key_sha256 TEXT NOT NULL,
        key TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        evaluation_id INTEGER NOT NULL REFERENCES evaluations(id),
        created_at TEXT NOT NULL,
        UNIQUE (api_key_sha256, key)
    )
"""


def _sha256(conn):
    import hashlib

    conn.create_function(
        "sha256_hex", 1, lambda text: hashlib.sha256(text.encode()).hexdigest(),
        deterministic=True,
    )


def up(conn):
    _sha256(conn)
    conn.execute("ALTER TABLE api_idempotency_keys RENAME TO api_idempotency_keys_old")
    conn.execute(BY_API_KEY)
    conn.execute(
        """
        INSERT INTO api_idempotency_keys (id, account_id, api_key_sha256, key, request_hash,
                                          evaluation_id, created_at)
        SELECT k.id, k.account_id, sha256_hex(a.api_key), k.key, k.request_hash,
               k.evaluation_id, k.created_at
          FROM api_idempotency_keys_old k
          JOIN accounts a ON a.id = k.account_id
         ORDER BY k.id
        """
    )
    conn.execute("DROP TABLE api_idempotency_keys_old")
    conn.execute(
        "CREATE INDEX idx_api_idempotency_keys_account ON api_idempotency_keys (account_id, id)"
    )


def down(conn):
    conn.execute("ALTER TABLE api_idempotency_keys RENAME TO api_idempotency_keys_new")
    conn.execute(BY_ACCOUNT)
    # Two keys of one account may have used the same string; the first stays.
    conn.execute(
        """
        INSERT INTO api_idempotency_keys (id, account_id, key, request_hash, evaluation_id,
                                          created_at)
        SELECT id, account_id, key, request_hash, evaluation_id, created_at
          FROM api_idempotency_keys_new n
         WHERE id = (SELECT MIN(id) FROM api_idempotency_keys_new
                      WHERE account_id = n.account_id AND key = n.key)
         ORDER BY id
        """
    )
    conn.execute("DROP TABLE api_idempotency_keys_new")
