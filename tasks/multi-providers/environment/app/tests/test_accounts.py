import pytest

from plentiful import accounts, events


def test_create_account(conn):
    account = accounts.create(conn, "  Acme Robotics ", "Ops@Acme.test")
    assert account.name == "Acme Robotics"
    assert account.owner_email == "ops@acme.test"
    assert account.api_key.startswith("pk_live_")
    assert account.is_active
    assert events.history(conn, "account.created")[0]["payload"]["account_id"] == account.id


def test_duplicate_name_rejected(conn, account):
    with pytest.raises(accounts.AccountError):
        accounts.create(conn, "Acme Robotics", "someone@else.test")


@pytest.mark.parametrize("email", ["", "nope", "a@b", "two words@x.test"])
def test_bad_email_rejected(conn, email):
    with pytest.raises(accounts.AccountError):
        accounts.create(conn, "Some Co", email)


def test_lookup_by_api_key(conn, account):
    assert accounts.get_by_api_key(conn, account.api_key) == account
    assert accounts.get_by_api_key(conn, "pk_live_nope") is None


def test_get_missing_account(conn):
    with pytest.raises(accounts.AccountNotFound):
        accounts.get(conn, 999)


def test_suspend_and_reactivate(conn, account):
    assert not accounts.set_status(conn, account.id, "suspended").is_active
    assert accounts.set_status(conn, account.id, "active").is_active
    with pytest.raises(accounts.AccountError):
        accounts.set_status(conn, account.id, "deleted")
