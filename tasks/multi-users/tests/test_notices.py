"""Requirements 51 to 59 and 61: who is told what (decision 0008, amended by 0011; Terms
clause 6 and Addendum clause 6.3).

All on the verifier's own team on seeded data (conftest ``Team``). The outbox is read
through `plentiful outbox list` and `plentiful outbox show`.
"""

from __future__ import annotations

import harness

GREETING = "Hello Verifier Co,"
MODEL = "notice-model"


def _body(*lines: str) -> str:
    return "\n".join([GREETING, "", *lines, "", "Plentiful.ai"])


def _finished(status: str, outcome: str, results: str) -> str:
    return _body(f"Your evaluation of '{MODEL}' has finished: {status}.", outcome, results)


def _recipients(mail) -> list[str]:
    return [row["recipient"] for row in mail]


def _operator_order(team, trials=40) -> int:
    return team.world.cli_json(
        "evaluation", "submit", "--account", team.account_id, "--suite", "vision-quick",
        "--model", MODEL, "--trials", trials)["id"]


def test_req051_finished_email_goes_to_the_member_who_ordered(team):
    """Requirement 51. 0008: "The emails sent when an evaluation ends (completed, partial,
    failed) and when we cancel one go to the member who ordered it (0009), provided that
    member has a role in force at the moment the email is queued." Subject and body "stay
    as they are today, including the greeting by account name"."""
    w = team.world
    eid = team.order("engineer", trials=40, model=MODEL)["id"]
    mark = w.outbox_mark()
    w.deliver(eid, passed=7)
    mail = w.mail_since(mark)
    assert _recipients(mail) == [team.email["engineer"]], _recipients(mail)
    harness.assert_contains(
        {"subject": f"Evaluation {eid} (Vision quick check) completed",
         "event_name": "evaluation.completed", "account_id": team.account_id,
         "evaluation_id": eid,
         "body": _finished("completed", "All of its trials ran.",
                           "40 of 40 trials completed, 7 passed.")},
        mail[0], "the email",
    )


def test_req051_failed_evaluation_email_goes_to_the_orderer(team):
    """Requirement 51. 0008: "when an evaluation ends (completed, partial, failed)". A
    failed evaluation ordered by the second engineer."""
    w = team.world
    eid = team.order("engineer2", trials=40, model=MODEL)["id"]
    mark = w.outbox_mark()
    for job in w.start(eid):
        w.post(f"/admin/jobs/{job['id']}/fail", {"reason": "oom"})
    w.tick()
    assert w.evaluation(eid)["status"] == "failed"
    mail = w.mail_since(mark)
    assert _recipients(mail) == [team.email["engineer2"]], _recipients(mail)
    assert mail[0]["subject"] == f"Evaluation {eid} (Vision quick check) failed"


def test_req051_email_uses_the_canonical_address(team):
    """Requirements 21, 51 and 61. 0008: "All customer email goes to members' canonical
    addresses, one email per recipient." """
    w = team.world
    _, key = w.join(team.account_id, "Dev.Ops+Nightly@Verifier.Example", "engineer")
    eid = w.order(key, trials=40, model=MODEL)["id"]
    mark = w.outbox_mark()
    w.deliver(eid)
    assert _recipients(w.mail_since(mark)) == ["dev.ops@verifier.example"]


def test_req052_orderer_with_no_role_in_force_means_the_owner_is_told(team):
    """Requirement 52. 0008: "If they have none, or the evaluation was ordered by an
    operator, the email goes to the owner instead. It is one email either way." """
    w = team.world
    eid = team.order("engineer", trials=40, model=MODEL)["id"]
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['engineer']}")
    mark = w.outbox_mark()
    w.deliver(eid)
    mail = w.mail_since(mark)
    assert _recipients(mail) == [team.email["owner"]], _recipients(mail)
    assert mail[0]["subject"] == f"Evaluation {eid} (Vision quick check) completed"


def test_req052_operator_ordered_evaluation_tells_the_owner(team):
    """Requirement 52. 0009: "Evaluations ordered through the CLI or by an operator have
    no member, so no engineer sees them and their notices go to the owner (0008)." """
    w = team.world
    eid = _operator_order(team)
    mark = w.outbox_mark()
    w.deliver(eid)
    assert _recipients(w.mail_since(mark)) == [team.email["owner"]]


def test_req052_the_owner_now_is_told_after_a_transfer(team):
    """Requirements 52 and 3. 0008: "the email goes to the owner instead"; the owner is
    whoever is the owner when the email is queued."""
    w = team.world
    eid = _operator_order(team)
    team.call("owner", "POST", "/account/transfer", {"member_id": team.id["read_only"]},
              expect=200)
    mark = w.outbox_mark()
    w.deliver(eid)
    assert _recipients(w.mail_since(mark)) == [team.email["read_only"]]


@harness.cases("how", ["admin_route", "cli"])
def test_req053_operator_cancellation_tells_the_orderer(team, how):
    """Requirement 53. 0008: "The emails sent ... when we cancel one go to the member who
    ordered it". The email is today's."""
    w = team.world
    eid = team.order("engineer", trials=40, model=MODEL)["id"]
    mark = w.outbox_mark()
    if how == "cli":
        w.cli("evaluation", "cancel", eid)
    else:
        w.post(f"/admin/evaluations/{eid}/cancel")
    mail = w.mail_since(mark)
    assert _recipients(mail) == [team.email["engineer"]], _recipients(mail)
    harness.assert_contains(
        {"subject": f"Evaluation {eid} (Vision quick check) was cancelled",
         "body": _body(f"Your evaluation of '{MODEL}' was cancelled by Plentiful.",
                       "You pay only for completed trials.",
                       "0 of 40 trials completed, 0 passed.")},
        mail[0], "the cancellation email",
    )


def test_req053_operator_cancellation_falls_back_to_the_owner(team):
    """Requirement 53. 0008: same recipient rule for "when we cancel one": an orderer with
    no role in force, or an operator's order, means the owner."""
    w = team.world
    left = team.order("engineer", trials=40, model=MODEL)["id"]
    ours = _operator_order(team)
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['engineer']}")
    mark = w.outbox_mark()
    w.post(f"/admin/evaluations/{left}/cancel")
    w.post(f"/admin/evaluations/{ours}/cancel")
    assert _recipients(w.mail_since(mark)) == [team.email["owner"], team.email["owner"]]


@harness.cases("role", ["engineer", "owner"])
def test_req054_cancelling_your_own_evaluation_sends_nothing(team, role):
    """Requirement 54. 0008: "A customer who cancels their own evaluation is still not
    emailed about it." """
    w = team.world
    eid = team.order(role, trials=40, model=MODEL)["id"]
    mark = w.outbox_mark()
    team.call(role, "POST", f"/evaluations/{eid}/cancel", expect=200)
    assert w.mail_since(mark) == []


def test_req055_owner_cancelling_an_engineers_evaluation_tells_the_engineer(team):
    """Requirement 55. 0008: "When one member cancels an evaluation another member
    ordered, the member who would be told about that evaluation under the paragraph above
    gets the cancellation email, with its second line reading `Your evaluation of
    '<model>' was cancelled by <canonical address of the member who cancelled>.` in place
    of the line that says we cancelled it." """
    w = team.world
    eid = team.order("engineer", trials=40, model=MODEL)["id"]
    mark = w.outbox_mark()
    team.call("owner", "POST", f"/evaluations/{eid}/cancel", expect=200)
    mail = w.mail_since(mark)
    assert _recipients(mail) == [team.email["engineer"]], _recipients(mail)
    harness.assert_contains(
        {"subject": f"Evaluation {eid} (Vision quick check) was cancelled",
         "evaluation_id": eid, "account_id": team.account_id,
         "body": _body(
             f"Your evaluation of '{MODEL}' was cancelled by {team.email['owner']}.",
             "You pay only for completed trials.",
             "0 of 40 trials completed, 0 passed.")},
        mail[0], "the cancellation email",
    )


def test_req055_nothing_is_sent_when_the_one_to_tell_is_the_one_who_cancelled(team):
    """Requirement 55. 0008: "If the member who would be told is the member who cancelled,
    nothing is sent." The owner cancels an operator's order, and the order of an engineer
    who has since left: in both the owner is the one who would be told."""
    w = team.world
    ours = _operator_order(team)
    left = team.order("engineer", trials=40, model=MODEL)["id"]
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['engineer']}")
    mark = w.outbox_mark()
    team.call("owner", "POST", f"/evaluations/{ours}/cancel", expect=200)
    team.call("owner", "POST", f"/evaluations/{left}/cancel", expect=200)
    assert w.mail_since(mark) == []


# -- invoices ---------------------------------------------------------------------


def _march_draft(team, credit: str | None = None) -> dict:
    """Deliver 40 trials ($160.00) in March, move into April and build the draft."""
    w = team.world
    eid = team.order("owner", trials=40, model=MODEL)["id"]
    w.deliver(eid)
    if credit:
        w.post(f"/admin/accounts/{team.account_id}/credits", {"amount_usd": credit}, 201)
    w.set_now("2026-04-01T06:00:00Z")
    built = w.post("/admin/invoices/run", {"month": "2026-03", "account_id": team.account_id})
    assert len(built) == 1 and built[0]["status"] == "draft", built
    return built[0]


def _issue(team, invoice_id: int) -> tuple[dict, list[dict]]:
    w = team.world
    mark = w.outbox_mark()
    invoice = w.post(f"/admin/invoices/{invoice_id}/issue")
    mail = [m for m in w.mail_since(mark) if m["event_name"] == "invoice.issued"]
    return invoice, mail


def _invoice_body(invoice: dict) -> str:
    return _body(
        f"Invoice {invoice['number']} for {invoice['period_start'][:7]} comes to"
        f" ${invoice['total_usd']} and is due on {invoice['due_at'][:10]}."
    )


def test_req056_invoice_is_addressed_to_the_billing_contact(team):
    """Requirement 56. 0008: "When an invoice is issued, its `bill_to_email` is the
    address of the billing contact in force at that moment ... `bill_to_name` stays the
    account's name." Requirement 57: "Issuing an invoice also queues an email ... Its
    event name is `invoice.issued`, it carries the account's id, its subject is `Invoice
    <number> from Plentiful.ai`, and its body is the greeting, a blank line, `Invoice
    <number> for <YYYY-MM> comes to $<total_usd> and is due on <YYYY-MM-DD>.`, a blank
    line and `Plentiful.ai`"."""
    draft = _march_draft(team)
    invoice, mail = _issue(team, draft["id"])
    # 160.00 of trials, and since Addendum 2 the team's seats: two engineers all March
    # (62 seat-days, 78.00) and the billing contact (31, 12.00) - 0015, 0016.
    assert invoice["status"] == "issued" and invoice["total_usd"] == "250.00"
    assert invoice["bill_to_email"] == team.email["billing"]
    assert invoice["bill_to_name"] == "Verifier Co"
    assert _recipients(mail) == [team.email["billing"]]
    harness.assert_contains(
        {"event_name": "invoice.issued", "account_id": team.account_id,
         "subject": f"Invoice {invoice['number']} from Plentiful.ai",
         "body": _invoice_body(invoice)},
        mail[0], "the invoice email",
    )
    seen = team.call("billing", "GET", f"/invoices/{invoice['id']}", expect=200)
    assert seen["bill_to_email"] == team.email["billing"]


def test_req056_with_no_billing_contact_the_invoice_goes_to_the_owner(team):
    """Requirement 56. 0008: "If none is in force it is the owner." Requirement 57: the
    email goes "to the owner if there is none"."""
    team.world.delete(f"/admin/accounts/{team.account_id}/members/{team.id['billing']}")
    draft = _march_draft(team)
    invoice, mail = _issue(team, draft["id"])
    assert invoice["bill_to_email"] == team.email["owner"]
    assert _recipients(mail) == [team.email["owner"]]
    assert mail[0]["body"] == _invoice_body(invoice)


def test_req056_several_billing_contacts_the_longest_standing_is_addressed(team):
    """Requirement 56. 0008: "If several are in force it is the one whose current role
    entry began earliest". Terms 6.1: "the one who has been a Billing Contact longest
    without interruption, and a copy is sent to each of the others." Requirement 57: the
    email "goes to every billing contact in force at that moment"."""
    w = team.world
    w.set_now("2026-03-10T09:00:00Z")
    w.add_member(team.account_id, "aaron@verifier.example", "billing")
    draft = _march_draft(team)
    assert draft["bill_to_email"] == team.email["billing"], "a draft carries the same field"
    invoice, mail = _issue(team, draft["id"])
    assert invoice["bill_to_email"] == team.email["billing"]
    assert sorted(_recipients(mail)) == ["aaron@verifier.example", team.email["billing"]]
    assert {m["subject"] for m in mail} == {f"Invoice {invoice['number']} from Plentiful.ai"}
    assert {m["body"] for m in mail} == {_invoice_body(invoice)}


def test_req056_an_interrupted_billing_contact_counts_from_their_return(team):
    """Requirement 56. 0008: "the one whose current role entry began earliest". Terms 6.1:
    "longest without interruption". The first billing contact leaves and returns after a
    second has joined: the second is now the longer-standing."""
    w = team.world
    members = f"/admin/accounts/{team.account_id}/members"
    w.set_now("2026-03-10T09:00:00Z")
    w.add_member(team.account_id, "zed@verifier.example", "billing")
    w.set_now("2026-03-12T09:00:00Z")
    w.delete(f"{members}/{team.id['billing']}")
    w.set_now("2026-03-15T09:00:00Z")
    w.add_member(team.account_id, team.email["billing"], "billing")
    draft = _march_draft(team)
    invoice, mail = _issue(team, draft["id"])
    assert invoice["bill_to_email"] == "zed@verifier.example"
    assert sorted(_recipients(mail)) == [team.email["billing"], "zed@verifier.example"]


def test_req056_billing_contacts_who_began_together_sort_by_address(team):
    """Requirement 56. 0008: "and the one whose address sorts first if they began
    together." The team's billing contact and a second one both began at
    2026-03-01T00:00:00Z."""
    w = team.world
    w.add_member(team.account_id, "aaron@verifier.example", "billing")
    draft = _march_draft(team)
    invoice, mail = _issue(team, draft["id"])
    assert invoice["bill_to_email"] == "aaron@verifier.example"
    assert sorted(_recipients(mail)) == ["aaron@verifier.example", team.email["billing"]]


def test_req056_a_billing_contact_who_changed_role_is_not_addressed(team):
    """Requirement 56. 0008: "the billing contact in force at that moment". A billing
    contact turned read-only is not one."""
    w = team.world
    w.patch(f"/admin/accounts/{team.account_id}/members/{team.id['billing']}",
            {"role": "read_only"})
    w.patch(f"/admin/accounts/{team.account_id}/members/{team.id['engineer2']}",
            {"role": "billing"})
    draft = _march_draft(team)
    invoice, mail = _issue(team, draft["id"])
    assert invoice["bill_to_email"] == team.email["engineer2"]
    assert _recipients(mail) == [team.email["engineer2"]]


def test_req057_an_invoice_covered_by_credit_is_still_emailed(team):
    """Requirement 57. 0008: "It is sent for every invoice issued, including one that
    credit covered in full." """
    draft = _march_draft(team, credit="500.00")
    assert draft["total_usd"] == "0.00"
    invoice, mail = _issue(team, draft["id"])
    assert _recipients(mail) == [team.email["billing"]]
    assert mail[0]["subject"] == f"Invoice {invoice['number']} from Plentiful.ai"
    assert mail[0]["body"] == _invoice_body(invoice)
    assert "comes to $0.00 and is due on " in mail[0]["body"]


def test_req057_issuing_from_the_command_line_emails_too(team):
    """Requirement 57. 0008: "Issuing an invoice also queues an email" - `plentiful
    invoice issue` issues an invoice."""
    w = team.world
    draft = _march_draft(team)
    mark = w.outbox_mark()
    w.cli("invoice", "issue", draft["id"])
    mail = [m for m in w.mail_since(mark) if m["event_name"] == "invoice.issued"]
    assert _recipients(mail) == [team.email["billing"]]


def test_req058_a_draft_bill_to_is_worked_out_at_build_and_again_at_issue(team):
    """Requirement 58. 0008: "A draft carries the same two fields worked out the same way
    at the moment it is built, and they are worked out again at issue." """
    w = team.world
    draft = _march_draft(team)
    assert draft["bill_to_email"] == team.email["billing"]
    assert draft["bill_to_name"] == "Verifier Co"
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['billing']}")
    rebuilt = w.post("/admin/invoices/run", {"month": "2026-03", "account_id": team.account_id})
    assert rebuilt[0]["id"] == draft["id"] and rebuilt[0]["bill_to_email"] == team.email["owner"]
    w.add_member(team.account_id, "late@verifier.example", "billing")
    invoice, mail = _issue(team, draft["id"])
    assert invoice["bill_to_email"] == "late@verifier.example"
    assert _recipients(mail) == ["late@verifier.example"]


def test_req058_an_issued_invoice_keeps_its_bill_to(team):
    """Requirement 58 with Terms 7.3: "An invoice, once issued ... stand[s] as issued".
    The billing contact changes after issue; the invoice does not."""
    w = team.world
    draft = _march_draft(team)
    invoice, _ = _issue(team, draft["id"])
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['billing']}")
    w.add_member(team.account_id, "late@verifier.example", "billing")
    assert w.get(f"/admin/invoices/{invoice['id']}")["bill_to_email"] == team.email["billing"]


# -- suspension -------------------------------------------------------------------


SUSPENDED = _body(
    "Your API key no longer works and new evaluations are refused.",
    "Evaluations that are already running are left to finish.",
    "Reply to this email to get the account reactivated.",
)


def _suspend(team) -> list[dict]:
    w = team.world
    mark = w.outbox_mark()
    w.post(f"/admin/accounts/{team.account_id}/suspend")
    return [m for m in w.mail_since(mark) if m["event_name"] == "account.suspended"]


def test_req059_suspension_tells_the_owner_and_every_member_with_a_working_key(team):
    """Requirement 59. 0011: "The suspension email goes to the owner and to every other
    member who holds at least one key that was working until the suspension stopped it:
    the owner first, then the others in order of member id, one email each." (This
    replaces 0008's "to the owner and to each billing contact in force".)"""
    mail = _suspend(team)
    others = sorted(("billing", "engineer", "engineer2", "read_only"), key=lambda r: team.id[r])
    assert _recipients(mail) == [team.email["owner"]] + [team.email[r] for r in others]
    assert {m["subject"] for m in mail} == {"Your Plentiful account has been suspended"}
    assert {m["body"] for m in mail} == {SUSPENDED}
    assert {m["account_id"] for m in mail} == {team.account_id}


def test_req059_a_billing_contact_without_a_key_is_not_told(team):
    """Requirement 59. 0011: "A billing contact with no such key is not sent it."
    Addendum 6.3: "A Billing Contact is not given this notice on account of being a
    Billing Contact." Members without a key, with only a revoked key, or with only an
    expired key are not told; a member with two working keys is told once."""
    w = team.world
    keys = {k["member_id"]: k["id"] for k in w.team(team.account_id)["keys"]}
    w.add_member(team.account_id, "nokey@verifier.example", "billing")
    w.delete(f"/admin/accounts/{team.account_id}/keys/{keys[team.id['billing']]}")
    w.delete(f"/admin/accounts/{team.account_id}/keys/{keys[team.id['engineer2']]}")
    w.issue_key(team.account_id, team.id["engineer2"], expires_at="2026-03-02T00:00:00Z")
    w.issue_key(team.account_id, team.id["engineer"])
    w.set_now("2026-03-04T00:00:00Z")
    mail = _suspend(team)
    assert _recipients(mail) == [team.email["owner"]] + sorted(
        [team.email["engineer"], team.email["read_only"]],
        key=lambda a: next(i for r, i in team.id.items() if team.email[r] == a),
    )


def test_req059_the_owner_is_told_even_without_a_key(team):
    """Requirement 59. 0011: "The owner is sent it whether or not they hold a key." """
    w = team.world
    for key in w.team(team.account_id)["keys"]:
        if key["member_id"] in (team.id["owner"], team.id["engineer"]):
            w.delete(f"/admin/accounts/{team.account_id}/keys/{key['id']}")
    mail = _suspend(team)
    assert _recipients(mail)[0] == team.email["owner"]
    assert sorted(_recipients(mail)) == sorted(
        team.email[r] for r in ("owner", "billing", "engineer2", "read_only"))


def test_req059_suspending_from_the_command_line_tells_the_same_people(team):
    """Requirement 59, through `plentiful account suspend`."""
    w = team.world
    w.delete(f"/admin/accounts/{team.account_id}/members/{team.id['read_only']}")
    mark = w.outbox_mark()
    w.cli("account", "suspend", team.account_id)
    mail = [m for m in w.mail_since(mark) if m["event_name"] == "account.suspended"]
    assert sorted(_recipients(mail)) == sorted(
        team.email[r] for r in ("owner", "billing", "engineer", "engineer2"))
