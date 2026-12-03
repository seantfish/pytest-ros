"""EpisodeMonitor against a real ROS 2 graph. Needs rclpy, std_msgs, and std_srvs."""

import threading

import pytest

from support.fake_ros import wait_until

pytestmark = pytest.mark.ros

rclpy = pytest.importorskip("rclpy")
from rclpy.executors import SingleThreadedExecutor  # noqa: E402
std_msgs = pytest.importorskip("std_msgs.msg")
std_srvs = pytest.importorskip("std_srvs.srv")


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
    assert wait_until(lambda: not list(ros_monitor.node.clients), timeout=2.0)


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
