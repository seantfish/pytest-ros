"""Action conditions and send_action_goal(), using a fake action client."""

import threading
import time
from types import SimpleNamespace

import pytest

from pytest_ros.monitor import MonitorStopped
from support.fake_ros import ActionBehavior, FakeGoalStatus, FakeNode, wait_until

SUCCEEDED = FakeGoalStatus.STATUS_SUCCEEDED
CANCELED = FakeGoalStatus.STATUS_CANCELED
ABORTED = FakeGoalStatus.STATUS_ABORTED


class FibonacciAction:
    """Stand-in action type."""


@pytest.fixture
def monitor(make_monitor):
    return make_monitor()


def register_action(monitor, behavior=None, **kwargs):
    if behavior is not None:
        FakeNode.action_behaviors["/act"] = behavior
    kwargs.setdefault("goal", "goal")
    monitor.register_action_condition("act_ok", "/act", FibonacciAction, **kwargs)
    (client,) = monitor.node.action_clients
    return client


def returns(status, result=None, feedback=()):
    def execute(server_goal):
        for item in feedback:
            server_goal.publish_feedback(item)
        return status, result
    return execute


def run_until_canceled(feedback="moving", limit=5.0):
    """A continuous action: publishes feedback until canceled, then reports CANCELED."""
    def execute(server_goal):
        deadline = time.monotonic() + limit
        while not server_goal.cancel_requested.wait(0.01):
            server_goal.publish_feedback(feedback)
            if time.monotonic() > deadline:
                return ABORTED, None
        return CANCELED, SimpleNamespace(stopped=True)
    return execute


def final(monitor, name="act_ok"):
    assert wait_until(lambda: monitor.get_condition(name) is not None)
    return monitor.get_condition(name)


# register_action_condition()

def test_action_condition_creates_client_and_sends_goal(monitor):
    client = register_action(monitor)
    assert (client.action_type, client.action_name) == (FibonacciAction, "/act")
    assert final(monitor) is True
    assert client.goals == ["goal"]


def test_action_condition_is_pending_while_goal_runs(monitor):
    release = threading.Event()

    def execute(server_goal):
        release.wait(5.0)
        return SUCCEEDED, None

    client = register_action(monitor, ActionBehavior(execute=execute))
    assert wait_until(lambda: client.goals)
    assert monitor.get_condition("act_ok") is None
    release.set()
    assert final(monitor) is True


def test_each_action_condition_has_its_own_client(monitor):
    monitor.register_action_condition("a", "/act", FibonacciAction, "g1")
    monitor.register_action_condition("b", "/act", FibonacciAction, "g2")
    assert final(monitor, "a") is True and final(monitor, "b") is True
    assert [c.goals for c in monitor.node.action_clients] == [["g1"], ["g2"]]
    assert not any(c.destroyed for c in monitor.node.action_clients)


def test_action_condition_calls_goal_factory(monitor):
    client = register_action(monitor, goal=lambda: "made")
    assert final(monitor) is True
    assert client.goals == ["made"]


def test_rejected_goal_fails_condition(monitor):
    register_action(monitor, ActionBehavior(accept=False))
    assert final(monitor) is False


@pytest.mark.parametrize("status", [ABORTED, CANCELED])
def test_goal_that_does_not_succeed_fails_condition(monitor, status):
    register_action(monitor, ActionBehavior(execute=returns(status)))
    assert final(monitor) is False


def test_failed_result_future_fails_condition(monitor):
    def execute(server_goal):
        raise RuntimeError("server crashed")

    register_action(monitor, ActionBehavior(execute=execute))
    assert final(monitor) is False


@pytest.mark.parametrize("result, expected", [(5, True), (3, False)])
def test_value_check_receives_result_message(monitor, result, expected):
    behavior = ActionBehavior(execute=returns(SUCCEEDED, SimpleNamespace(value=result)))
    register_action(monitor, behavior, value_check=lambda r: r.value == 5)
    assert final(monitor) is expected


def test_value_check_that_raises_fails_condition(monitor):
    register_action(monitor, value_check=lambda r: r.missing)
    assert final(monitor) is False


def test_feedback_check_passes_if_any_feedback_passes(monitor):
    seen = []
    behavior = ActionBehavior(execute=returns(SUCCEEDED, feedback=[1, 7, 2]))

    def check(feedback):
        seen.append(feedback)
        return feedback > 5

    register_action(monitor, behavior, feedback_check=check)
    assert final(monitor) is True
    assert seen == [1, 7]  # Checked in order until one passes


def test_feedback_check_fails_condition_if_no_feedback_passes(monitor):
    behavior = ActionBehavior(execute=returns(SUCCEEDED, feedback=[1, 2]))
    register_action(monitor, behavior, feedback_check=lambda f: f > 5)
    assert final(monitor) is False


def test_feedback_check_fails_condition_without_feedback(monitor):
    register_action(monitor, feedback_check=lambda f: True)
    assert final(monitor) is False


def test_feedback_check_that_raises_counts_as_failing(monitor):
    behavior = ActionBehavior(execute=returns(SUCCEEDED, feedback=["bad", 9]))
    register_action(monitor, behavior, feedback_check=lambda f: f > 5)
    assert final(monitor) is True


# cancel_after

def test_cancel_after_cancels_continuous_action(monitor):
    seen = []
    client = register_action(
        monitor, ActionBehavior(execute=run_until_canceled()),
        cancel_after=0.2, feedback_check=lambda f: seen.append(f) or True,
    )
    start = time.monotonic()
    assert final(monitor) is True
    assert time.monotonic() - start >= 0.2
    (handle,) = client.goal_handles
    assert handle.cancel_calls == 1
    assert seen == ["moving"]


def test_cancel_after_still_applies_feedback_check(monitor):
    register_action(
        monitor, ActionBehavior(execute=run_until_canceled(feedback="stuck")),
        cancel_after=0.1, feedback_check=lambda f: f == "moving",
    )
    assert final(monitor) is False


def test_cancel_after_still_applies_value_check(monitor):
    register_action(
        monitor, ActionBehavior(execute=run_until_canceled()),
        cancel_after=0.1, value_check=lambda r: not r.stopped,
    )
    assert final(monitor) is False


def test_goal_that_finishes_before_cancel_after_is_not_canceled(monitor):
    client = register_action(monitor, cancel_after=5.0)
    assert final(monitor) is True
    (handle,) = client.goal_handles
    assert handle.cancel_calls == 0


def test_canceled_goal_fails_when_cancel_after_did_not_fire(monitor):
    register_action(monitor, ActionBehavior(execute=returns(CANCELED)), cancel_after=5.0)
    assert final(monitor) is False


def test_negative_cancel_after_is_rejected(monitor):
    with pytest.raises(ValueError, match="cancel_after"):
        monitor.register_action_condition("act_ok", "/act", FibonacciAction, "g", cancel_after=-1)


# start_on_status and timeouts, as for service conditions

def test_action_condition_starts_on_status(monitor):
    monitor.register_condition("armed")
    monitor.register_status("go", ["armed"])
    client = register_action(monitor, start_on_status="go")
    assert not wait_until(lambda: client.goals, timeout=0.3)
    monitor.set_condition("armed", True)
    assert final(monitor) is True


def test_action_timeout_starts_after_start_on_status(monitor):
    monitor.register_condition("armed")
    monitor.register_status("go", ["armed"])
    register_action(monitor, ActionBehavior(available=False), start_on_status="go", timeout=0.2)
    assert not wait_until(lambda: monitor.get_condition("act_ok_timeout"), timeout=0.5)
    assert monitor.get_condition("act_ok") is None
    monitor.set_condition("armed", True)
    assert wait_until(lambda: monitor.get_condition("act_ok_timeout") is True)
    assert monitor.get_condition("act_ok") is False


def test_unknown_start_on_status_is_rejected(monitor):
    with pytest.raises(ValueError, match="start_on_status"):
        monitor.register_action_condition("act_ok", "/act", FibonacciAction, "g", start_on_status="nope")
    assert monitor.node.action_clients == []


def test_action_condition_waits_for_server(monitor):
    behavior = ActionBehavior(available=False)
    client = register_action(monitor, behavior)
    assert not wait_until(lambda: client.goals, timeout=0.2)
    behavior.available = True
    assert final(monitor) is True


def test_action_timeout_without_server_fails_condition(monitor):
    register_action(monitor, ActionBehavior(available=False), timeout=0.2)
    assert monitor.get_condition("act_ok_timeout") is False
    assert wait_until(lambda: monitor.get_condition("act_ok_timeout") is True)
    assert monitor.get_condition("act_ok") is False
    assert monitor.get_status("timeout") is False


def test_action_timeout_cancels_running_goal(monitor):
    client = register_action(monitor, ActionBehavior(execute=run_until_canceled()), timeout=0.2)
    assert wait_until(lambda: monitor.get_condition("act_ok_timeout") is True)
    assert monitor.get_condition("act_ok") is False
    (handle,) = client.goal_handles
    assert handle.cancel_calls == 1


def test_fatal_action_timeout_triggers_episode_timeout(monitor):
    register_action(monitor, ActionBehavior(available=False), timeout=0.2, timeout_is_fatal=True)
    assert wait_until(lambda: monitor.get_status("timeout"))
    assert monitor.get_status("complete") is True


def test_action_condition_cannot_be_set_manually(monitor):
    register_action(monitor, timeout=5.0)
    for name in ("act_ok", "act_ok_timeout"):
        with pytest.raises(ValueError, match="not a manual condition"):
            monitor.set_condition(name, True)


def test_shutdown_cancels_running_goal(make_monitor):
    monitor = make_monitor()
    client = register_action(monitor, ActionBehavior(execute=run_until_canceled()))
    assert wait_until(lambda: client.goal_handles)
    monitor.shutdown()
    (handle,) = client.goal_handles
    assert wait_until(lambda: handle.cancel_calls == 1)
    assert monitor.get_condition("act_ok") is None


# send_action_goal()

def test_send_action_goal_returns_handle_feedback_and_result(monitor):
    result = SimpleNamespace(sequence=[0, 1, 1])
    FakeNode.action_behaviors["/act"] = ActionBehavior(
        execute=returns(SUCCEEDED, result, feedback=["f1", "f2"])
    )
    goal_handle, feedback, response = monitor.send_action_goal("/act", FibonacciAction, "goal", timeout=5.0)
    assert goal_handle.accepted
    assert feedback == ["f1", "f2"]
    assert (response.status, response.result) == (SUCCEEDED, result)


def test_send_action_goal_reports_rejection(monitor):
    FakeNode.action_behaviors["/act"] = ActionBehavior(accept=False)
    goal_handle, feedback, response = monitor.send_action_goal("/act", FibonacciAction, "goal")
    assert not goal_handle.accepted
    assert (feedback, response) == ([], None)


def test_send_action_goal_destroys_its_client(monitor):
    monitor.send_action_goal("/act", FibonacciAction, "goal", timeout=5.0)
    (client,) = monitor.node.action_clients
    assert client.destroyed


def test_send_action_goal_destroys_its_client_on_timeout(monitor):
    FakeNode.action_behaviors["/act"] = ActionBehavior(available=False)
    with pytest.raises(TimeoutError):
        monitor.send_action_goal("/act", FibonacciAction, "goal", timeout=0.1)
    (client,) = monitor.node.action_clients
    assert client.destroyed


def test_send_action_goal_timeout_without_server(monitor):
    FakeNode.action_behaviors["/act"] = ActionBehavior(available=False)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        monitor.send_action_goal("/act", FibonacciAction, "goal", timeout=0.2)
    assert time.monotonic() - start < 2.0


def test_send_action_goal_timeout_cancels_goal(monitor):
    FakeNode.action_behaviors["/act"] = ActionBehavior(execute=run_until_canceled())
    with pytest.raises(TimeoutError):
        monitor.send_action_goal("/act", FibonacciAction, "goal", timeout=0.2)
    ((handle,),) = [c.goal_handles for c in monitor.node.action_clients]
    assert handle.cancel_calls == 1


def test_send_action_goal_raises_when_monitor_stops(monitor):
    FakeNode.action_behaviors["/act"] = ActionBehavior(available=False)
    threading.Timer(0.1, monitor.shutdown).start()
    with pytest.raises(MonitorStopped):
        monitor.send_action_goal("/act", FibonacciAction, "goal")
