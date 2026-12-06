"""EpisodeMonitor against a real ROS 2 graph. Needs rclpy, std_msgs, and std_srvs.

The action tests also need example_interfaces and are skipped without it.
"""

import threading
import time

import pytest

pytestmark = pytest.mark.ros

rclpy = pytest.importorskip("rclpy")
from rclpy.executors import SingleThreadedExecutor  # noqa: E402
std_msgs = pytest.importorskip("std_msgs.msg")
std_srvs = pytest.importorskip("std_srvs.srv")
try:
    from example_interfaces.action import Fibonacci
except ImportError:
    Fibonacci = None
needs_fibonacci = pytest.mark.skipif(Fibonacci is None, reason="example_interfaces is not installed")


@pytest.fixture
def helper_node(ros_context):
    """A node for publishers and services, spun in its own thread."""
    node = rclpy.create_node("pytest_ros_helper")
    executor = SingleThreadedExecutor()
    executor.add_node(node)
    thread = threading.Thread(target=executor.spin, daemon=True)
    thread.start()
    yield node
    executor.shutdown()
    thread.join(timeout=2.0)
    node.destroy_node()


def publish_repeatedly(node, topic, make_msg, period=0.1):
    publisher = node.create_publisher(std_msgs.String, topic, 10)
    return node.create_timer(period, lambda: publisher.publish(make_msg()))


def test_ros_context_is_active(ros_context):
    assert rclpy.ok()


def test_topic_condition(ros_monitor, helper_node):
    publish_repeatedly(helper_node, "/pytest_ros/chatter", lambda: std_msgs.String(data="Hello World"))
    ros_monitor.register_topic_condition(
        "hello", "/pytest_ros/chatter", std_msgs.String,
        value_check=lambda msg: msg.data.startswith("Hello"),
    )
    ros_monitor.register_status("success", ["hello"])
    ros_monitor.add_condition_to_status("complete", "success")
    ros_monitor.set_timeout(15.0)
    assert ros_monitor.wait_for_status("success")


def test_topic_condition_with_failing_check_times_out(ros_monitor, helper_node):
    publish_repeatedly(helper_node, "/pytest_ros/other", lambda: std_msgs.String(data="nope"))
    ros_monitor.register_topic_condition(
        "hello", "/pytest_ros/other", std_msgs.String,
        value_check=lambda msg: msg.data == "yes",
    )
    ros_monitor.register_status("success", ["hello"])
    ros_monitor.set_timeout(2.0)
    assert ros_monitor.wait_for_status("success") is False
    assert ros_monitor.get_condition("hello") is False
    assert ros_monitor.get_status("timeout") is True


def test_service_condition(ros_monitor, helper_node):
    calls = []

    def handle(request, response):
        calls.append(request)
        response.success = len(calls) >= 2
        response.message = f"call {len(calls)}"
        return response

    helper_node.create_service(std_srvs.Trigger, "/pytest_ros/ready", handle)
    ros_monitor.register_service_condition(
        "ready", "/pytest_ros/ready", std_srvs.Trigger, std_srvs.Trigger.Request(),
        value_check=lambda response: response.success, period=0.2, timeout=15.0,
    )
    ros_monitor.register_status("success", ["ready"])
    ros_monitor.set_timeout(20.0)
    assert ros_monitor.wait_for_status("success")
    assert len(calls) == 2


@pytest.fixture
def fibonacci_server(ros_context):
    """A Fibonacci action server. ``order < 0`` runs until canceled.

    It uses a multithreaded executor and a reentrant callback group so cancel
    requests are handled while a goal executes.
    """
    from rclpy.action import ActionServer, CancelResponse
    from rclpy.callback_groups import ReentrantCallbackGroup
    from rclpy.executors import MultiThreadedExecutor

    def execute(goal_handle):
        sequence = [0, 1]
        steps = goal_handle.request.order
        while steps < 0 or len(sequence) < steps:
            if goal_handle.is_cancel_requested:
                goal_handle.canceled()
                return Fibonacci.Result(sequence=sequence)
            sequence.append(sequence[-1] + sequence[-2])
            goal_handle.publish_feedback(Fibonacci.Feedback(sequence=sequence))
            time.sleep(0.05)
        goal_handle.succeed()
        return Fibonacci.Result(sequence=sequence)

    node = rclpy.create_node("pytest_ros_fibonacci")
    server = ActionServer(
        node, Fibonacci, "/pytest_ros/fibonacci", execute,
        cancel_callback=lambda request: CancelResponse.ACCEPT,
        callback_group=ReentrantCallbackGroup(),
    )
    executor = MultiThreadedExecutor()
    executor.add_node(node)
    thread = threading.Thread(target=executor.spin, daemon=True)
    thread.start()
    yield node
    executor.shutdown()
    thread.join(timeout=2.0)
    server.destroy()
    node.destroy_node()


@needs_fibonacci
def test_action_condition(ros_monitor, fibonacci_server):
    ros_monitor.register_action_condition(
        "fib", "/pytest_ros/fibonacci", Fibonacci, Fibonacci.Goal(order=6),
        value_check=lambda result: list(result.sequence) == [0, 1, 1, 2, 3, 5],
        feedback_check=lambda feedback: len(feedback.sequence) >= 4,
        timeout=15.0,
    )
    ros_monitor.register_status("success", ["fib"])
    ros_monitor.add_condition_to_status("complete", "success")
    ros_monitor.set_timeout(20.0)
    assert ros_monitor.wait_for_status("success")


@needs_fibonacci
def test_action_condition_cancel_after(ros_monitor, fibonacci_server):
    ros_monitor.register_action_condition(
        "servo", "/pytest_ros/fibonacci", Fibonacci, Fibonacci.Goal(order=-1),
        feedback_check=lambda feedback: len(feedback.sequence) >= 3,
        cancel_after=0.5, timeout=15.0,
    )
    ros_monitor.register_status("success", ["servo"])
    ros_monitor.set_timeout(20.0)
    assert ros_monitor.wait_for_status("success")


@needs_fibonacci
def test_send_action_goal(ros_monitor, fibonacci_server):
    from action_msgs.msg import GoalStatus

    goal_handle, feedback, result = ros_monitor.send_action_goal(
        "/pytest_ros/fibonacci", Fibonacci, Fibonacci.Goal(order=5), timeout=15.0,
    )
    assert goal_handle.accepted
    assert result.status == GoalStatus.STATUS_SUCCEEDED
    assert list(result.result.sequence) == [0, 1, 1, 2, 3]
    assert [list(f.sequence) for f in feedback][-1] == [0, 1, 1, 2, 3]


@needs_fibonacci
def test_fatal_action_timeout_when_server_is_missing(ros_monitor):
    ros_monitor.register_action_condition(
        "missing", "/pytest_ros/no_action", Fibonacci, Fibonacci.Goal(order=3),
        timeout=1.0, timeout_is_fatal=True,
    )
    ros_monitor.register_status("success", ["missing"])
    ros_monitor.set_timeout(20.0)
    assert ros_monitor.wait_for_status("success") is False
    assert ros_monitor.get_condition("missing_timeout") is True
    assert ros_monitor.get_status("timeout") is True


def test_fatal_service_timeout_when_service_is_missing(ros_monitor):
    ros_monitor.register_service_condition(
        "missing", "/pytest_ros/does_not_exist", std_srvs.Trigger, std_srvs.Trigger.Request(),
        timeout=1.0, timeout_is_fatal=True,
    )
    ros_monitor.register_status("success", ["missing"])
    ros_monitor.set_timeout(20.0)
    assert ros_monitor.wait_for_status("success") is False
    assert ros_monitor.get_condition("missing_timeout") is True
    assert ros_monitor.get_status("timeout") is True
