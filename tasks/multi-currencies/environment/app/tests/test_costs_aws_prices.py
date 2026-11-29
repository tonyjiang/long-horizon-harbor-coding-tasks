from decimal import Decimal as D

import pytest

from plentiful.costs import AwsPriceNotFound, CostError, aws_prices

from billing_helpers import SINCE


def test_on_demand_prices_have_history(conn):
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "1.006", SINCE)
    aws_prices.set_on_demand_price(conn, "g5.xlarge", "0.95", "2026-03-15T00:00:00Z")
    assert aws_prices.on_demand_price_at(conn, "g5.xlarge")["usd_per_hour"] == D("1.0060")
    late = aws_prices.on_demand_price_at(conn, "g5.xlarge", "2026-03-15T00:00:00Z")
    assert late["usd_per_hour"] == D("0.9500")
    assert [p["instance_type"] for p in aws_prices.price_list(conn)] == ["g5.xlarge"]
    history = aws_prices.history(conn, "g5.xlarge")
    assert [(h["usd_per_hour"], h["effective_until"]) for h in history] == [
        (D("1.0060"), "2026-03-15T00:00:00Z"),
        (D("0.9500"), None),
    ]


def test_price_is_stored_as_four_place_text(conn):
    aws_prices.set_on_demand_price(conn, "p5.4xlarge", "6.88", SINCE)
    stored = conn.execute(
        "SELECT usd_per_hour, typeof(usd_per_hour) FROM aws_instance_prices"
    ).fetchone()
    assert tuple(stored) == ("6.8800", "text")


def test_setting_the_same_moment_again_corrects_the_price(conn):
    first = aws_prices.set_on_demand_price(conn, "g6.xlarge", "0.8048", SINCE)
    again = aws_prices.set_on_demand_price(conn, "g6.xlarge", "0.8050", SINCE)
    assert again["id"] == first["id"]
    assert len(aws_prices.history(conn)) == 1


def test_price_validation(conn):
    with pytest.raises(CostError, match="unknown EC2 instance type"):
        aws_prices.set_on_demand_price(conn, "m5.large", "0.096")
    with pytest.raises(CostError):
        aws_prices.set_on_demand_price(conn, "g5.xlarge", "0")
    with pytest.raises(ValueError):
        aws_prices.set_on_demand_price(conn, "g5.xlarge", 1.006)
    with pytest.raises(AwsPriceNotFound):
        aws_prices.on_demand_price_at(conn, "p5.4xlarge")
    assert aws_prices.price_list(conn) == []
