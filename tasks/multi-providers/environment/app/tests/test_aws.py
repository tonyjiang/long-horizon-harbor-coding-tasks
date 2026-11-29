import pytest

from plentiful.providers.aws import AwsError, instance_arn, parse_arn


def test_run_instances_returns_running_instances(aws):
    launched = aws.run_instances("g5.xlarge", 2, az="us-east-1b")
    assert len(launched) == 2
    assert {i["state"] for i in launched} == {"running"}
    assert all(i["instance_id"].startswith("i-") and len(i["instance_id"]) == 19 for i in launched)
    assert launched[0]["az"] == "us-east-1b"


def test_instance_ids_are_unique(aws):
    ids = [i["instance_id"] for i in aws.run_instances("g6.xlarge", 5)]
    ids += [i["instance_id"] for i in aws.run_instances("g6.xlarge", 5)]
    assert len(set(ids)) == 10


def test_state_is_shared_between_clients(aws):
    from plentiful.providers import aws as aws_mod

    launched = aws.run_instances("g5.xlarge", 1)
    other = aws_mod.get_client()
    assert other.describe_instances([launched[0]["instance_id"]])[0]["state"] == "running"


def test_capacity_limit_is_all_or_nothing(aws):
    aws.set_capacity("p5.4xlarge", 2)
    aws.run_instances("p5.4xlarge", 1)
    with pytest.raises(AwsError) as excinfo:
        aws.run_instances("p5.4xlarge", 2)
    assert excinfo.value.code == "InsufficientInstanceCapacity"
    assert len(aws.describe_instances()) == 1


def test_terminate_is_idempotent(aws):
    instance_id = aws.run_instances("g5.xlarge", 1)[0]["instance_id"]
    aws.terminate_instances([instance_id])
    aws.terminate_instances([instance_id])
    assert aws.describe_instances([instance_id])[0]["state"] == "terminated"


def test_terminate_unknown_instance_fails(aws):
    with pytest.raises(AwsError) as excinfo:
        aws.terminate_instances(["i-00000000000000000"])
    assert excinfo.value.code == "InvalidInstanceID.NotFound"


def test_unknown_instance_type_rejected(aws):
    with pytest.raises(AwsError):
        aws.run_instances("m5.large", 1)


def test_interrupt_marks_instance_terminated(aws):
    instance_id = aws.run_instances("g5.xlarge", 1)[0]["instance_id"]
    aws.interrupt(instance_id)
    described = aws.describe_instances([instance_id])[0]
    assert described["state"] == "terminated"
    assert described["state_reason"] == "Server.InternalError"


def test_arn_round_trip(aws):
    instance = aws.run_instances("g5.xlarge", 1)[0]
    parsed = parse_arn(instance["arn"])
    assert parsed == {
        "region": "us-east-1",
        "account_id": "481516234200",
        "instance_id": instance["instance_id"],
    }
    assert instance_arn(**parsed) == instance["arn"]


def test_parse_arn_rejects_garbage():
    with pytest.raises(ValueError):
        parse_arn("arn:aws:s3:::bucket")
