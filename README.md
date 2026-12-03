# pytest-ros

[![CI](https://github.com/seantfish/pytest-ros/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/seantfish/pytest-ros/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pytest-ros)](https://pypi.org/project/pytest-ros/)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fseantfish%2Fpytest-ros%2Fmain%2Fpyproject.toml)](https://github.com/seantfish/pytest-ros/blob/main/pyproject.toml)
[![ROS 2](https://img.shields.io/badge/ROS%202%20CI-Jazzy-22314E)](https://docs.ros.org/en/jazzy/)
[![License](https://img.shields.io/pypi/l/pytest-ros)](https://pypi.org/project/pytest-ros/)

A pytest plugin for integration testing of ROS 2 systems.

## Compatibility

- **Python and ROS:** Python 3.11 or newer, using the interpreter your ROS 2 `rclpy` was built for. That rules out Humble (Python 3.10). CI tests Jazzy (Python 3.12).
- **OS:** Linux. Process management uses POSIX process groups (`os.setsid`, `os.killpg`), so Windows is not supported.

## Dependencies

Provided by your ROS 2 installation, not by PyPI:

- `rclpy`: used by the fixtures and the monitor.
- `sensor_msgs`: used by `VideoRecorder`.
- Any message, service, or launch packages your tests use.

`pip` cannot install these, so they are not listed in the package metadata. Install them with your ROS distribution (for example `sudo apt install ros-<distro>-ros-base`).

ROS is initialized only when a test requests `ros_context` or `ros_monitor`. Without a sourced ROS environment the plugin still loads, tests that do not use those fixtures run normally, and tests that do are skipped with a message saying `rclpy` is not importable.

## Installation

Source ROS, plus your workspace overlay if tests use your own packages:

```bash
source /opt/ros/<distro>/setup.bash
source /path/to/ros_ws/install/setup.bash   # optional overlay
```

Then install into the ROS Python, as is common for ROS packages from PyPI:

```bash
pip install --break-system-packages pytest-ros
pytest
```

Or install into a virtual environment, keeping it separate from apt-installed packages. `--system-site-packages` keeps the ROS-installed `rclpy` importable:

```bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install pytest-ros
pytest
```

The plugin loads automatically; no `conftest.py` setup is needed.

Recent `opencv-python-headless` releases require NumPy 2, while ROS distributions on Ubuntu ship NumPy 1 through apt, so `pip` installs NumPy 2 alongside the ROS copy. If a ROS package you use, such as `cv_bridge`, needs NumPy 1, add a constraint and `pip` will pick a compatible OpenCV release:

```bash
pip install pytest-ros "numpy<2"
```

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

## Processes

`ros_process_manager.run(package, executable, arguments=None)` runs `ros2 run ...`. `ros_process_manager.launch(package, launch_file, arguments=None)` runs `ros2 launch ...`. Both return a `subprocess.Popen` handle immediately, without waiting for nodes to be ready; use a monitor condition for that. For anything that is not a ROS package, such as a plain Python script, `ros_process_manager.runner([sys.executable, "script.py", ...])` starts the given argument list and tracks it in the same way.

```python
with ros_process_manager.launch("my_bringup", "system.launch.py", ["use_sim_time:=false"]) as proc:
    ...  # test body
```

Leaving the `with` block calls `ros_process_manager.stop_process(proc)`, also when the test body raises. You can call `stop_process()` directly instead.

- Each command runs in its own process group without a shell, so arguments are passed as-is and shell syntax (pipes, redirects, `$VAR`) is not interpreted.
- `stop_process()` sends `SIGTERM` to the whole process group so nodes can shut down cleanly. If the group is still running after the grace period (5 seconds by default, set with `ROSProcessManager(grace_period=...)` or `stop_process(proc, grace_period=...)`), it sends `SIGKILL`. It then reaps the process and stops tracking it. Calling it again, or on a process that already exited, does nothing.
- `terminate_all()`, called at fixture teardown, stops every process group the manager started in the same way, plus any process whose environment carries the manager's `ROS_SESSION_ID`, which catches children that left the group. Processes that `psutil` cannot inspect are skipped.

## Monitor

The monitor tracks named **conditions**. Each one is `None` (pending), `True`, or `False`. **Statuses** combine conditions with `trigger="ALL"` (the default) or `"ANY"`. A status can also be used as a condition of another status.

- `register_topic_condition(name, topic, msg_type, value_check=None)`: the condition becomes `True` on any message, or takes the result of `value_check(msg)`. It is re-evaluated on every message.
- `register_service_condition(name, service, srv_type, srv_req, value_check=None, period=1.0, start_on_status=None, timeout=None, timeout_is_fatal=False)`: a background thread calls the service every `period` seconds until `value_check(response)` passes, and then the condition becomes `True`. `srv_req` may be a request object or a callable that returns one. `start_on_status` delays polling until that status is true. If `timeout` passes first, the condition becomes `False`. The `timeout` clock starts when polling starts, so time spent waiting for `start_on_status` does not count; use the episode timeout to bound that wait. With `timeout_is_fatal=True`, that also triggers the episode `timeout` status.
- `register_action_condition(name, action, action_type, goal, value_check=None, feedback_check=None, start_on_status=None, cancel_after=None, timeout=None, timeout_is_fatal=False)`: a background thread waits for the action server and sends one goal (it is not retried). The condition stays `None` while the goal runs. It becomes `True` if the goal is accepted and succeeds, `value_check(result)` passes on the Result message, and `feedback_check(feedback)` passes for at least one Feedback message. Otherwise it becomes `False`. `goal` may be a Goal message or a callable that returns one. For continuous actions such as servoing, `cancel_after` requests cancellation that many seconds after the goal is accepted, and a goal canceled this way counts as succeeded. `start_on_status`, `timeout`, and `timeout_is_fatal` work as for service conditions, and a timeout also cancels the goal.
- `send_action_goal(action, action_type, goal, timeout=None)`: sends a goal from the test and blocks until it ends. It returns `(goal_handle, feedback_list, result)`, where `result.status` is an `action_msgs/GoalStatus` code and `result.result` is the Result message. A rejected goal returns `result=None`. If `timeout` passes first, the goal is canceled and `TimeoutError` is raised.
- `register_condition(name)` and `set_condition(name, value)`: a manual condition that your test sets to `True`, `False`, or `None`. `set_condition()` raises `KeyError` for an unknown name and `ValueError` for statuses, topic, service, or action conditions, or non-boolean values.
- `register_status(name, conditions, trigger="ALL")`, `add_condition_to_status(status, condition)`, `get_status(name)`. An unknown trigger or an unregistered condition raises `ValueError`. A status can only reference statuses registered before it, and `add_condition_to_status()` raises `ValueError` if the change would create a cycle.

All monitor methods are thread-safe. Topic callbacks, service and action worker threads, and the test thread can update and read conditions at the same time.

Built-in statuses:

- `timeout`: true once the episode timeout set by `set_timeout()` expires, or a fatal service or action timeout occurs.
- `complete`: true when `timeout` is true or `mark_complete()` was called. Add your own conditions to it to end a wait early, for example on success or on a failure condition.

`wait_for_status(name)` polls until the status is true (returns `True`), or until `complete` becomes true (returns `False`). **Call `set_timeout(seconds)` before `wait_for_status()`.** The fixture creates the monitor without a timeout, and waiting without one raises `TypeError`. `set_timeout()` also restarts the episode clock. The episode timeout fires within 0.1 s (`EpisodeMonitor.SPIN_TIMEOUT_SEC`) after it expires, or later if a callback is still running at that moment. Once the episode timeout fires, the monitor stops processing callbacks, so use a new test (and a new monitor) for further checks.

Service example, using the `demo_nodes_cpp` add-two-ints server:

```python
from example_interfaces.srv import AddTwoInts


def test_add_two_ints(ros_process_manager, ros_monitor):
    with ros_process_manager.run("demo_nodes_cpp", "add_two_ints_server"):
        ros_monitor.register_service_condition(
            "sum_ok",
            "/add_two_ints",
            AddTwoInts,
            AddTwoInts.Request(a=2, b=3),
            value_check=lambda response: response.sum == 5,
            timeout=10.0,
        )
        ros_monitor.register_status("success", ["sum_ok"])
        ros_monitor.set_timeout(15.0)

        assert ros_monitor.wait_for_status("success")
```

Action example, using the `examples_rclpy_minimal_action_server` Fibonacci server. It returns `order + 1` numbers and publishes the growing sequence as feedback:

```python
from example_interfaces.action import Fibonacci


def test_fibonacci(ros_process_manager, ros_monitor):
    with ros_process_manager.run("examples_rclpy_minimal_action_server", "server"):
        ros_monitor.register_action_condition(
            "fib_ok",
            "/fibonacci",
            Fibonacci,
            Fibonacci.Goal(order=4),
            value_check=lambda result: list(result.sequence) == [0, 1, 1, 2, 3],
            feedback_check=lambda feedback: len(feedback.sequence) >= 3,
            timeout=10.0,
        )
        ros_monitor.register_status("success", ["fib_ok"])
        ros_monitor.set_timeout(15.0)
        assert ros_monitor.wait_for_status("success")

        goal_handle, feedback, result = ros_monitor.send_action_goal(
            "/fibonacci", Fibonacci, Fibonacci.Goal(order=3), timeout=10.0
        )
        assert goal_handle.accepted
        assert list(result.result.sequence) == [0, 1, 1, 2]
        assert len(feedback) == 2
```

## VideoRecorder

`VideoRecorder` writes a `sensor_msgs/Image` topic to an MP4 file.

Pass it a node that is already spinning, such as `ros_monitor.node`. The recorder never spins, destroys, or shuts down that node or its ROS context. Passing a node name instead of a node raises `TypeError`. The output directory must already exist; `start()` raises `VideoWriterError` if it does not.

```python
from pytest_ros.video_recorder import VideoRecorder


def test_camera(ros_monitor, tmp_path):
    with VideoRecorder(ros_monitor.node, "/camera/image_raw", str(tmp_path / "camera.mp4")):
        ...  # exercise the system and assert
```

The `with` block calls `start()` on entry and `stop()` on exit, which unsubscribes and closes the file. If the body raises, an error from `stop()` is logged and added as a note to the body's exception instead of replacing it. You can also call `start()` and `stop()` yourself.

The file is created when the first frame arrives, so no file is created if no frame is received. If the writer cannot be opened at that point (for example, the `mp4v` codec is unavailable), or writing a frame fails, the error is logged, later frames are ignored, and `stop()` raises `VideoWriterError`. The first frame sets the video size; later frames with a different size are dropped with a warning and counted in `recorder.dropped_frames`.

Each recorder records once. Calling `start()` a second time, or after `stop()`, raises `RuntimeError`. `start()` and `stop()` can be called from different threads; a `stop()` that overlaps `start()` waits for it and then removes the subscription. `stop()` always tries both to unsubscribe and to close the file. If one step fails it raises that error; if several things failed (including a writer error from recording) it raises them together in an `ExceptionGroup`. Calling `stop()` again does nothing.

## Development

`pip install pytest-ros[dev]` adds `hatch`, `black`, `pytest-cov`, and `coverage`. See [`tests/README.md`](https://github.com/seantfish/pytest-ros/blob/main/tests/README.md) for running the test suite, the ROS integration tests, and coverage.
