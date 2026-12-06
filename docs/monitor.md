# Monitor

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
