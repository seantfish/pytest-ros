"""Topic and service conditions, using fake subscriptions and service clients."""

from types import SimpleNamespace

import pytest

from support.fake_ros import FakeNode, ServiceBehavior, wait_until


class StringMsg:
    """Stand-in message type."""


class TriggerSrv:
    """Stand-in service type."""


@pytest.fixture
def monitor(make_monitor):
    return make_monitor()


def deliver(monitor, topic, msg):
    (sub,) = [s for s in monitor.node.subscriptions if s.topic == topic]
    sub.callback(msg)


# Topic conditions.

def test_topic_condition_subscribes_with_given_type_and_topic(monitor):
    monitor.register_topic_condition("hello", "/chatter", StringMsg)
    (sub,) = monitor.node.subscriptions
    assert (sub.msg_type, sub.topic, sub.qos) == (StringMsg, "/chatter", 10)
    assert monitor.get_condition("hello") is None


def test_topic_condition_true_on_any_message(monitor):
    monitor.register_topic_condition("hello", "/chatter", StringMsg)
    deliver(monitor, "/chatter", SimpleNamespace(data="anything"))
    assert monitor.get_condition("hello") is True


def test_topic_condition_reevaluates_value_check_per_message(monitor):
    monitor.register_topic_condition(
        "big", "/value", StringMsg, value_check=lambda msg: msg.data > 5
    )
    monitor.register_status("success", ["big"])
    deliver(monitor, "/value", SimpleNamespace(data=1))
    assert monitor.get_condition("big") is False
    deliver(monitor, "/value", SimpleNamespace(data=10))
    assert monitor.get_status("success") is True
    deliver(monitor, "/value", SimpleNamespace(data=2))
    assert monitor.get_status("success") is False


# Service conditions.

def register_service(monitor, behavior, **kwargs):
    FakeNode.service_behaviors["/svc"] = behavior
    kwargs.setdefault("srv_req", "request")
    kwargs.setdefault("period", 0.01)
    monitor.register_service_condition("svc_ok", "/svc", TriggerSrv, **kwargs)
    (client,) = monitor.node.created_clients
    return client


def test_service_condition_creates_client(monitor):
    client = register_service(monitor, ServiceBehavior(), value_check=lambda r: True)
    assert (client.srv_type, client.service_name) == (TriggerSrv, "/svc")


def test_service_condition_true_on_any_response(monitor):
    client = register_service(monitor, ServiceBehavior())
    assert wait_until(lambda: monitor.get_condition("svc_ok"))
    assert client.requests == ["request"]


def test_service_condition_polls_until_value_check_passes(monitor):
    responses = iter([False, False, True])
    behavior = ServiceBehavior(responder=lambda request: SimpleNamespace(success=next(responses)))
    client = register_service(monitor, behavior, value_check=lambda r: r.success)
    assert wait_until(lambda: monitor.get_condition("svc_ok"))
    assert len(client.requests) == 3


def test_service_condition_stays_pending_while_check_fails(monitor):
    behavior = ServiceBehavior(responder=lambda request: SimpleNamespace(success=False))
    client = register_service(monitor, behavior, value_check=lambda r: r.success)
    assert wait_until(lambda: len(client.requests) >= 3)
    assert monitor.get_condition("svc_ok") is None


def test_service_condition_calls_request_factory_each_time(monitor):
    made = []

    def make_request():
        made.append(object())
        return made[-1]

    responses = iter([False, True])
    behavior = ServiceBehavior(responder=lambda request: next(responses))
    client = register_service(monitor, behavior, srv_req=make_request, value_check=bool)
    assert wait_until(lambda: monitor.get_condition("svc_ok"))
    assert client.requests == made
    assert len(made) == 2


def test_service_condition_survives_failed_calls(monitor):
    calls = iter([RuntimeError("boom"), "ok"])

    def responder(request):
        result = next(calls)
        if isinstance(result, Exception):
            raise result
        return result

    register_service(monitor, ServiceBehavior(responder=responder))
    assert wait_until(lambda: monitor.get_condition("svc_ok"))


def test_service_condition_waits_for_service_to_appear(monitor):
    behavior = ServiceBehavior(available=False)
    client = register_service(monitor, behavior)
    assert not wait_until(lambda: client.requests, timeout=0.2)
    behavior.available = True
    assert wait_until(lambda: monitor.get_condition("svc_ok"))


def test_service_condition_starts_on_status(monitor):
    monitor.register_condition("armed")
    monitor.register_status("go", ["armed"])
    client = register_service(monitor, ServiceBehavior(), start_on_status="go")
    assert not wait_until(lambda: client.requests, timeout=0.3)
    monitor.set_condition("armed", True)
    assert wait_until(lambda: monitor.get_condition("svc_ok"))


def test_service_timeout_fails_condition(monitor):
    register_service(monitor, ServiceBehavior(available=False), timeout=0.2)
    assert monitor.get_condition("svc_ok_timeout") is False
    # The worker sets svc_ok to False and then svc_ok_timeout to True, so wait
    # for the later update before checking both.
    assert wait_until(lambda: monitor.get_condition("svc_ok_timeout") is True)
    assert monitor.get_condition("svc_ok") is False
    assert monitor.get_status("timeout") is False


def test_fatal_service_timeout_triggers_episode_timeout(monitor):
    register_service(monitor, ServiceBehavior(available=False), timeout=0.2, timeout_is_fatal=True)
    assert wait_until(lambda: monitor.get_status("timeout"))
    assert monitor.get_status("complete") is True


def test_service_timeout_applies_while_check_keeps_failing(monitor):
    behavior = ServiceBehavior(responder=lambda request: False)
    register_service(monitor, behavior, value_check=bool, timeout=0.3)
    assert wait_until(lambda: monitor.get_condition("svc_ok_timeout"))
    assert monitor.get_condition("svc_ok") is False


@pytest.mark.parametrize("succeeds", [True, False])
def test_service_condition_releases_client_before_monitor_shutdown(monitor, succeeds):
    if succeeds:
        register_service(monitor, ServiceBehavior())
        assert wait_until(lambda: monitor.get_condition("svc_ok") is True)
    else:
        register_service(monitor, ServiceBehavior(available=False), timeout=0.1)
        assert wait_until(lambda: monitor.get_condition("svc_ok_timeout") is True)

    assert wait_until(lambda: not monitor.node.clients)
    assert not monitor.node.destroyed
