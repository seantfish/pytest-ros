# Usage

ROS is initialized only when a test requests `ros_context` or `ros_monitor`. Without a sourced ROS environment the plugin still loads, tests that do not use those fixtures run normally, and tests that do are skipped with a message saying `rclpy` is not importable.

## Example

This example needs the `demo_nodes_cpp` and `std_msgs` ROS packages. Save it as `test_talker.py` and run `pytest test_talker.py` from a ROS-sourced shell.

```python
from std_msgs.msg import String


def test_demo_talker(ros_process_manager, ros_monitor):
    with ros_process_manager.run("demo_nodes_cpp", "talker"):
        ros_monitor.register_topic_condition(
            "hello",
            "/chatter",
            String,
            value_check=lambda msg: msg.data.startswith("Hello World"),
        )
        ros_monitor.register_status("success", ["hello"])
        ros_monitor.add_condition_to_status("complete", "success")
        ros_monitor.set_timeout(10.0)

        assert ros_monitor.wait_for_status("success")
```

For a larger example with a controller, readiness checks, and video recording, see [`examples/turtlesim`](https://github.com/seantfish/pytest-ros/tree/main/examples/turtlesim).

## Fixtures

| Fixture | Scope | Provides | Teardown |
| --- | --- | --- | --- |
| `ros_context` | session | Calls `rclpy.init()` on first use, or reuses a context that is already active | `rclpy.shutdown()` only if the fixture initialized the context and it is still active |
| `ros_process_manager` | function | `ROSProcessManager` with `run()` and `launch()` | `terminate_all()` |
| `ros_monitor` | function, uses `ros_context` | `EpisodeMonitor` whose node is already spinning in a background thread | `shutdown()` destroys the node |
