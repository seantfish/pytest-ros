"""In-memory stand-ins for the parts of rclpy that pytest-ros uses.

The fakes let the monitor, video recorder, and plugin be tested without a ROS
installation. They implement only the calls pytest-ros makes and record what
was called so tests can assert on it.
"""

import logging
import threading
import time


class FakeRclpy:
    """Module-level rclpy API: init, ok, shutdown, create_node.

    Mirrors rclpy's behavior of raising RuntimeError on a second init() or on
    shutdown() without init(). Every successful call is appended to ``events``
    and, when ``log_path`` is set, to that file (one event per line), so a
    pytest subprocess can report what happened.
    """

    def __init__(self, log_path=None):
        self._initialized = False
        self._log_path = log_path
        self.events = []

    def _record(self, event):
        self.events.append(event)
        if self._log_path:
            with open(self._log_path, "a") as f:
                f.write(event + "\n")

    def init(self, args=None, context=None):
        if self._initialized:
            raise RuntimeError("Context.init() must only be called once")
        self._initialized = True
        self._record("init")

    def ok(self, context=None):
        return self._initialized

    def shutdown(self, context=None):
        if not self._initialized:
            raise RuntimeError("Context must be initialized before it can be shutdown")
        self._initialized = False
        self._record("shutdown")

    def create_node(self, name, **kwargs):
        return FakeNode(name)


class FakeSubscription:
    def __init__(self, msg_type, topic, callback, qos):
        self.msg_type = msg_type
        self.topic = topic
        self.callback = callback
        self.qos = qos


class FakeFuture:
    def __init__(self):
        self._done = False
        self._result = None
        self._exception = None

    def set_result(self, result):
        self._result = result
        self._done = True

    def set_exception(self, exc):
        self._exception = exc
        self._done = True

    def done(self):
        return self._done

    def result(self):
        if self._exception is not None:
            raise self._exception
        return self._result


class ServiceBehavior:
    """How a fake service responds. Tests may change it while a client polls.

    ``responder(request)`` returns the response, or raises to make the
    future fail.
    """

    def __init__(self, available=True, responder=None):
        self.available = available
        self.responder = responder or (lambda request: object())


class FakeClient:
    def __init__(self, srv_type, service_name, behavior):
        self.srv_type = srv_type
        self.service_name = service_name
        self.behavior = behavior
        self._lock = threading.Lock()
        self._requests = []

    @property
    def requests(self):
        with self._lock:
            return list(self._requests)

    def wait_for_service(self, timeout_sec=None):
        if self.behavior.available:
            return True
        # Real clients block for timeout_sec. A short sleep keeps tests fast
        # while still yielding to other threads.
        time.sleep(min(timeout_sec or 0.01, 0.01))
        return False

    def call_async(self, request):
        with self._lock:
            self._requests.append(request)
        future = FakeFuture()
        try:
            future.set_result(self.behavior.responder(request))
        except Exception as exc:  # delivered through future.result()
            future.set_exception(exc)
        return future


class FakeGoalStatus:
    """The ``action_msgs.msg.GoalStatus`` status codes."""

    STATUS_UNKNOWN = 0
    STATUS_ACCEPTED = 1
    STATUS_EXECUTING = 2
    STATUS_CANCELING = 3
    STATUS_SUCCEEDED = 4
    STATUS_CANCELED = 5
    STATUS_ABORTED = 6


class ServerGoal:
    """What an ``ActionBehavior.execute`` function sees of a running goal."""

    def __init__(self, goal, feedback_callback):
        self.goal = goal
        self.cancel_requested = threading.Event()
        self._feedback_callback = feedback_callback

    def publish_feedback(self, feedback):
        if self._feedback_callback is not None:
            # Real clients pass a FeedbackMessage wrapping goal_id and feedback.
            self._feedback_callback(FakeFeedbackMessage(feedback))


class FakeFeedbackMessage:
    def __init__(self, feedback):
        self.feedback = feedback


class FakeResultResponse:
    """Stand-in for an action's GetResult response."""

    def __init__(self, status, result):
        self.status = status
        self.result = result


def succeed(goal):
    return FakeGoalStatus.STATUS_SUCCEEDED, object()


class ActionBehavior:
    """How a fake action server responds. Tests may change it while a client waits.

    ``execute(server_goal)`` runs in its own thread for each accepted goal
    and returns ``(status, result)``. If it raises, the result future fails.
    """

    def __init__(self, available=True, accept=True, execute=succeed):
        self.available = available
        self.accept = accept
        self.execute = execute


class FakeClientGoalHandle:
    def __init__(self, accepted, server_goal):
        self.accepted = accepted
        self.server_goal = server_goal
        self.result_future = FakeFuture()
        self.cancel_calls = 0

    def get_result_async(self):
        return self.result_future

    def cancel_goal_async(self):
        self.cancel_calls += 1
        self.server_goal.cancel_requested.set()
        future = FakeFuture()
        future.set_result(object())
        return future


class FakeActionClient:
    """Stand-in for ``rclpy.action.ActionClient``.

    Uses the node's ``action_behaviors[action_name]``, which defaults to an
    available server that accepts goals and succeeds at once.
    """

    def __init__(self, node, action_type, action_name):
        self.node = node
        self.action_type = action_type
        self.action_name = action_name
        self.behavior = node.action_behaviors.setdefault(action_name, ActionBehavior())
        self.goal_handles = []
        self.destroyed = False
        node.action_clients.append(self)

    @property
    def goals(self):
        return [handle.server_goal.goal for handle in self.goal_handles]

    def wait_for_server(self, timeout_sec=None):
        if self.behavior.available:
            return True
        time.sleep(min(timeout_sec or 0.01, 0.01))
        return False

    def send_goal_async(self, goal, feedback_callback=None):
        server_goal = ServerGoal(goal, feedback_callback)
        handle = FakeClientGoalHandle(self.behavior.accept, server_goal)
        self.goal_handles.append(handle)
        if handle.accepted:
            threading.Thread(target=self._run, args=(handle,), daemon=True).start()
        future = FakeFuture()
        future.set_result(handle)
        return future

    def destroy(self):
        self.destroyed = True

    def _run(self, handle):
        try:
            status, result = self.behavior.execute(handle.server_goal)
        except Exception as exc:
            handle.result_future.set_exception(exc)
        else:
            handle.result_future.set_result(FakeResultResponse(status, result))


class FakeNode:
    """Records subscriptions and clients instead of talking to a middleware.

    Set ``FakeNode.service_behaviors[service_name]`` before a client for that
    service is created to control how it responds. Unknown services are
    available and return a plain ``object()``. ``action_behaviors`` works the
    same way for action clients.
    """

    service_behaviors = {}
    action_behaviors = {}

    def __init__(self, name, **kwargs):
        self.name = name
        self.subscriptions = []
        self.clients = []
        self.action_clients = []
        self.destroyed = False
        self._logger = logging.getLogger(f"fake_node.{name}")

    def get_logger(self):
        return self._logger

    def create_subscription(self, msg_type, topic, callback, qos):
        sub = FakeSubscription(msg_type, topic, callback, qos)
        self.subscriptions.append(sub)
        return sub

    def destroy_subscription(self, sub):
        self.subscriptions.remove(sub)
        return True

    def create_client(self, srv_type, service_name):
        behavior = self.service_behaviors.setdefault(service_name, ServiceBehavior())
        client = FakeClient(srv_type, service_name, behavior)
        self.clients.append(client)
        return client

    def destroy_node(self):
        self.destroyed = True


class FakeExecutor:
    """Records every ``spin_once`` timeout.

    ``spin_delay`` makes each spin take at least that long, which simulates a
    slow callback holding the executor thread. Every spin sleeps at least 1 ms
    so a zero-timeout loop does not hog a CPU while the suite runs.
    ``shutdown()`` ends a spin in progress, so a long ``spin_delay`` does not
    keep the monitor thread alive past test teardown.
    """

    def __init__(self):
        self.nodes = []
        self.spin_delay = 0.0
        self.spin_count = 0
        self.spin_timeouts = set()
        self._shutdown = threading.Event()

    @property
    def is_shutdown(self):
        return self._shutdown.is_set()

    def add_node(self, node):
        self.nodes.append(node)

    def spin_once(self, timeout_sec=None):
        self.spin_count += 1
        self.spin_timeouts.add(timeout_sec)
        self._shutdown.wait(max(timeout_sec or 0.0, self.spin_delay, 0.001))

    def shutdown(self, timeout_sec=None):
        self._shutdown.set()
        return True


class FakeImage:
    """Stand-in for the sensor_msgs.msg.Image type."""


def import_video_recorder():
    """Import ``pytest_ros.video_recorder``, with stub ROS modules if ROS is missing.

    Without ROS the module fails to import: its ``msg: Image`` annotations
    are evaluated at definition time, but ``Image`` is only imported when
    rclpy is available. In that case this imports it once with stub
    ``rclpy`` and ``sensor_msgs`` modules in ``sys.modules``, then removes the
    stubs again. Tests patch the module's ``rclpy`` and ``Image`` globals as
    needed.
    """
    import importlib
    import sys
    import types

    import pytest_ros

    try:
        return importlib.import_module("pytest_ros.video_recorder")
    except NameError:
        if pytest_ros.RCLPY_AVAILABLE:
            raise

    stubs = {
        "rclpy": types.ModuleType("rclpy"),
        "rclpy.node": types.ModuleType("rclpy.node"),
        "sensor_msgs": types.ModuleType("sensor_msgs"),
        "sensor_msgs.msg": types.ModuleType("sensor_msgs.msg"),
    }
    stubs["rclpy.node"].Node = FakeNode
    stubs["rclpy"].node = stubs["rclpy.node"]
    stubs["sensor_msgs.msg"].Image = FakeImage
    stubs["sensor_msgs"].msg = stubs["sensor_msgs.msg"]

    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    pytest_ros.RCLPY_AVAILABLE = True
    try:
        return importlib.import_module("pytest_ros.video_recorder")
    finally:
        pytest_ros.RCLPY_AVAILABLE = False
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def wait_until(predicate, timeout=5.0, interval=0.01):
    """Poll ``predicate`` until it is truthy. Returns its last value."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(interval)
