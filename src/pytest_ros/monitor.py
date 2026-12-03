import time
import threading

from pytest_ros import RCLPY_AVAILABLE
if RCLPY_AVAILABLE:
    import rclpy
    from rclpy.node import Node
    from rclpy.executors import SingleThreadedExecutor
    from rclpy.action import ActionClient
    from action_msgs.msg import GoalStatus


import logging


class MonitorStopped(RuntimeError):
    """Raised by blocking monitor calls when the monitor shuts down mid-call."""


class EpisodeMonitor:
    """
    A class to monitor test episodes, enabling waiting for start conditions and monitoring for 
    termination conditions, both success and failure.

    Conditions can come from ROS topics (a message is received or meets a check), services (a
    polled response meets a check), actions (a goal's result and feedback meet checks), or be
    set manually by the test.
    """

    # Longest time the executor thread blocks waiting for work. It bounds how
    # late the episode timeout can fire and how long shutdown() can wait for
    # the thread if the executor does not wake it.
    SPIN_TIMEOUT_SEC = 0.1

    # Accepted values for the ``trigger`` argument of register_status().
    TRIGGERS = ('ANY', 'ALL')

    def __init__(
        self,
        name: str,
        timeout: float | None = None
    ):
        
        self.name = name
        self._logger = logging.getLogger(f'EpisodeMonitor.{self.name}')

        self._conditions = {} # dict of condition name to its 'value' (True/False/None) and 'interface' (e.g. subscriber or service client)
        self._statuses = {}
        self._action_clients = {}  # (action_name, action_type) -> ActionClient, shared by all goals
        
        # Monitor start time
        self._start_time = time.time()
        self._timeout = timeout
        # Guards conditions, statuses, and the episode clock. The executor
        # thread, service poll threads, and the caller's thread all use them.
        # Reentrant because status evaluation and registration nest.
        self._lock = threading.RLock()

        # Initialize the internal ROS 2 node
        self.node = Node(name)

        # Setup threading and execution infrastructure
        self._stop_event = threading.Event()
        self._is_running = threading.Event()
        
        self._executor = SingleThreadedExecutor()
        self._executor.add_node(self.node)
        
        self._spin_thread = threading.Thread(target=self._run, daemon=True)
        self._spin_thread.start()
        
        if not self._is_running.wait(timeout=2.0):
            raise RuntimeError("ROS 2 background executor failed to start.")
        
        # Create default statuses
        self.register_condition(condition_name='episode_timeout')
        self.register_condition(condition_name='episode_complete')  # Set by mark_complete()
        self.register_status(status_name='timeout', conditions=['episode_timeout'], trigger='ANY') # Evaluates to True if any timeouts occur
        self.register_status(status_name='complete', conditions=['timeout', 'episode_complete'], trigger='ANY') # True on timeout, mark_complete(), or any condition added to it
        
    def set_timeout(self, timeout: float | None):
        """Sets a new episode timeout in seconds, or None for no timeout.

        The episode clock starts when the monitor is created and restarts on
        every call to this method. When the clock passes the timeout, the
        'episode_timeout' condition is set and the 'timeout' status becomes True.

        Calling this method also clears an episode timeout that has already
        occurred, so 'timeout' (and 'complete', unless another of its
        conditions is True) becomes False again.
        """
        with self._lock:
            self._start_time = time.time()  # Reset start time whenever timeout is set
            self._timeout = timeout
            if self._conditions['episode_timeout']['value']:
                self._update_condition('episode_timeout', None)
        self._logger.info(f"Episode timeout set to {timeout} seconds from time {self._start_time}.")


    def register_condition(self, condition_name):
        """
        Registers a simple condition that can be manually set to True or False.

        Parameters:
            condition_name (str): The name of the condition.
        """
        with self._lock:
            self._check_not_status(condition_name)
            self._conditions[condition_name] = {'value': None, 'interface': 'manual'}  # Initialize condition value as None

    def set_condition(self, condition_name, value):
        """
        Sets the value of a condition registered with register_condition().

        Parameters:
            condition_name (str): The name of the condition.
            value (bool | None): True, False, or None (pending).

        Raises:
            KeyError: If the condition is not registered.
            ValueError: If the condition is a status, a topic, service, or
                action condition, or the value is not True, False, or None.
        """
        if value is not None and not isinstance(value, bool):
            raise ValueError(f"Condition value must be True, False, or None, got {value!r}.")
        with self._lock:
            info = self._conditions.get(condition_name)
            if info is None:
                raise KeyError(f"Condition '{condition_name}' is not registered.")
            if info['interface'] != 'manual':
                raise ValueError(
                    f"Condition '{condition_name}' is not a manual condition and cannot be set directly."
                )
            self._update_condition(condition_name, value)

    def mark_complete(self):
        """
        Marks the episode complete, so the 'complete' status becomes True and
        any wait_for_status() call returns.
        """
        self.set_condition('episode_complete', True)

    def get_condition(self, condition_name):
        """
        Retrieves the current value of a condition.

        Parameters:
            condition_name (str): The name of the condition.

        Returns:
            bool: The current value of the condition, or None if the condition is not registered.
        """
        with self._lock:
            condition_info = self._conditions.get(condition_name)
            if condition_info:
                return condition_info['value']
            return None

    def register_topic_condition(self, condition_name, topic_name, msg_type, value_check=None):
        """
        Registers a condition based on a ROS topic. 
        Conditions can be True, False, or None (not yet received).

        Parameters:
            condition_name (str): The name of the condition.
            topic_name (str): The name of the ROS topic to subscribe to.
            msg_type: The ROS message type to expect (e.g., std_msgs.msg.String).
            value_check (callable, optional): A function that takes a message and returns True if it meets the desired condition. If None, any message will suffice.
        """
        with self._lock:
            self._check_not_status(condition_name)
            self._conditions[condition_name] = {'value': None, 'interface': None}  # Initialize condition value as None
            self._conditions[condition_name]['interface'] = self._setup_subscription(
                condition_name=condition_name,
                topic_name=topic_name,
                msg_type=msg_type,
                value_check=value_check
            )

    

    def register_service_condition(self, 
        condition_name, 
        service_name, 
        srv_type,
        srv_req,
        value_check=None,
        period: float = 1.0,
        start_on_status: str = None,
        timeout: float = None,
        timeout_is_fatal: bool = False
    ):
        """
        Registers a condition based on a ROS service.

        Parameters:
            condition_name (str): The name of the condition.
            service_name (str): The name of the ROS service to call.
            srv_type: The ROS service type to expect (e.g., std_srvs.srv.Trigger).
            srv_req (srv_type.Request or callable): The request object or a function that returns the request object for the service call.
            value_check (callable, optional): A function that takes a service response and returns True if it meets the desired condition. If None, any response will suffice.
            period (float): How often to call the service in seconds.
            start_on_status (str, optional): If provided, the service calls will only start once this status is triggered.
            timeout (float, optional): Maximum time to keep trying the service call before giving up. If None, it will keep trying indefinitely.
            timeout_is_fatal (bool, optional): If True, the timeout will be reported as an episode timeout.
        """
        self._register_background_condition(
            condition_name, 'service', start_on_status, timeout, timeout_is_fatal
        )
        self._setup_client(
            condition_name=condition_name,
            service_name=service_name,
            srv_type=srv_type,
            srv_req=srv_req,
            value_check=value_check,
            period=period,
            start_on_status=start_on_status,
            timeout=timeout
        )

    def register_action_condition(self,
        condition_name,
        action_name,
        action_type,
        goal,
        value_check=None,
        feedback_check=None,
        start_on_status: str = None,
        cancel_after: float = None,
        timeout: float = None,
        timeout_is_fatal: bool = False
    ):
        """
        Registers a condition based on a single goal sent to a ROS action server.

        A background thread waits for the server, sends one goal, and waits
        for the result. The condition is None while the goal is pending and
        becomes True or False when it ends. It becomes True only if all of
        these hold:

        - The server accepted the goal.
        - The goal succeeded, or was canceled after ``cancel_after``.
        - ``value_check(result)`` returned True, if given.
        - ``feedback_check(feedback)`` returned True for at least one
          feedback message, if given.

        The goal is sent once and is not retried.

        Parameters:
            condition_name (str): The name of the condition.
            action_name (str): The name of the ROS action (e.g., '/fibonacci').
            action_type: The ROS action type (e.g., example_interfaces.action.Fibonacci).
            goal (action_type.Goal or callable): The goal message, or a function that returns it when the goal is sent.
            value_check (callable, optional): Takes the action's Result message and returns True if it meets the desired condition.
            feedback_check (callable, optional): Takes an action Feedback message and returns True if it meets the desired condition.
            start_on_status (str, optional): If provided, the goal is only sent once this status is triggered.
            cancel_after (float, optional): Seconds after the goal is accepted to request cancellation. Use this for continuous
                actions (such as servoing) that do not finish on their own. A goal canceled this way counts as successful.
            timeout (float, optional): Maximum time in seconds, from when the worker starts, to wait for the server and the result.
                On timeout the goal is canceled, the condition becomes False, and '<condition_name>_timeout' becomes True.
            timeout_is_fatal (bool, optional): If True, the timeout will be reported as an episode timeout.

        Raises:
            ValueError: If start_on_status is not a registered status, or a
                name is already used by a status.
        """
        if cancel_after is not None and cancel_after < 0:
            raise ValueError(f"cancel_after must be non-negative, got {cancel_after!r}.")
        self._register_background_condition(
            condition_name, 'action', start_on_status, timeout, timeout_is_fatal
        )
        client = self._get_action_client(action_name, action_type)

        feedback_passed = threading.Event()

        def on_feedback(feedback_msg):
            if feedback_check is None or feedback_passed.is_set():
                return
            try:
                if feedback_check(feedback_msg.feedback):
                    feedback_passed.set()
            except Exception as e:
                self.node.get_logger().error(f"[{condition_name}] feedback_check raised: {e!r}")

        def action_worker():
            if start_on_status and not self._wait_for_status_quietly(start_on_status):
                return
            deadline = None if timeout is None else time.monotonic() + timeout
            try:
                goal_msg = goal() if callable(goal) else goal
                goal_handle, response, cancel_sent = self._execute_goal(
                    client, goal_msg, deadline,
                    feedback_callback=on_feedback, cancel_after=cancel_after,
                )
            except TimeoutError:
                self.node.get_logger().error(f"[{condition_name}] Master timeout of {timeout}s exceeded.")
                self._update_condition(condition_name, False)
                self._update_condition(f'{condition_name}_timeout', True)
                return
            except MonitorStopped:
                return
            except Exception as e:
                self.node.get_logger().error(f"[{condition_name}] Action goal failed: {e!r}")
                self._update_condition(condition_name, False)
                return
            self._update_condition(condition_name, self._action_outcome(
                condition_name, goal_handle, response, cancel_sent,
                value_check, feedback_check, feedback_passed,
            ))

        threading.Thread(target=action_worker, daemon=True).start()

    def send_action_goal(self, action_name, action_type, goal, timeout: float = None):
        """
        Sends a goal to a ROS action server and blocks until the goal ends.

        The internal node keeps spinning, so feedback and the result arrive
        while this call waits. Call it from the test thread, not from a ROS
        callback.

        Parameters:
            action_name (str): The name of the ROS action (e.g., '/fibonacci').
            action_type: The ROS action type (e.g., example_interfaces.action.Fibonacci).
            goal (action_type.Goal): The goal message.
            timeout (float, optional): Maximum time in seconds to wait for the server and the result. If None, waits indefinitely.

        Returns:
            tuple: ``(goal_handle, feedback_list, result)``. ``goal_handle`` is
            the client goal handle; check ``goal_handle.accepted``.
            ``feedback_list`` holds the Feedback messages received, in order.
            ``result`` is the result response: ``result.status`` is an
            ``action_msgs.msg.GoalStatus`` code and ``result.result`` is the
            action's Result message. If the goal was rejected, ``result`` is None.

        Raises:
            TimeoutError: If the timeout passes first. An accepted goal is canceled before raising.
            MonitorStopped: If the monitor shuts down while waiting.
        """
        client = self._get_action_client(action_name, action_type)
        feedback = []
        deadline = None if timeout is None else time.monotonic() + timeout
        goal_handle, response, _ = self._execute_goal(
            client, goal, deadline,
            feedback_callback=lambda feedback_msg: feedback.append(feedback_msg.feedback),
        )
        return goal_handle, list(feedback), response
    
    def register_status(self, status_name, conditions, trigger='ALL'):
        """
        Registers a status to monitor.

        Parameters:
            status_name (str): The name of the status.
            conditions (list of str): Names of registered conditions or statuses that contribute to this status.
            trigger (str): 'ANY' or 'ALL' - determines how multiple conditions are evaluated.

        Raises:
            ValueError: If the trigger is not 'ANY' or 'ALL', a condition is
                not registered, the status refers to itself, or the name is
                already used by a condition.
        """
        if trigger not in self.TRIGGERS:
            raise ValueError(f"Invalid trigger {trigger!r} for status '{status_name}'; expected one of {self.TRIGGERS}.")
        conditions = list(conditions)
        with self._lock:
            # Prevent overwriting existing statuses
            if status_name in self._statuses:
                self._logger.warning(f"Status '{status_name}' is already registered. Skipping registration.")
                return
            if status_name in self._conditions:
                raise ValueError(f"Cannot register status '{status_name}': a condition with that name already exists.")
            if status_name in conditions:
                raise ValueError(f"Status '{status_name}' cannot depend on itself.")
            missing = [c for c in conditions if c not in self._conditions]
            if missing:
                raise ValueError(f"Status '{status_name}' refers to unregistered conditions: {missing}.")
            # Every condition already exists and the new status is not one of
            # them, so this registration cannot create a cycle.
            self._statuses[status_name] = {
                'trigger': trigger,
                'conditions': conditions
            }
            self._conditions[status_name] = {'value': None, 'interface': 'status'}  # The status itself is also a condition for nesting

    def add_condition_to_status(self, status_name, condition_name):
        """
        Dynamically adds a condition to an existing status.

        Parameters:
            status_name (str): The name of the status to update.
            condition_name (str): The name of the condition or status to add.

        Raises:
            ValueError: If the status or condition is not registered, or
                adding the condition would create a cycle between statuses.
        """
        with self._lock:
            if status_name not in self._statuses:
                raise ValueError(f"Status '{status_name}' not found. Cannot add condition '{condition_name}'.")
            if condition_name not in self._conditions:
                raise ValueError(f"Condition '{condition_name}' is not registered. Cannot add it to status '{status_name}'.")
            if self._depends_on(condition_name, status_name):
                raise ValueError(f"Adding '{condition_name}' to status '{status_name}' would create a cycle.")
            self._statuses[status_name]['conditions'].append(condition_name)

    def get_status(self, status_name):
        """
        Checks the status by dynamically resolving its underlying condition values.

        Returns:
            bool: True if the logical trigger condition is met, False otherwise.
        """
        with self._lock:
            if status_name not in self._statuses:
                self._logger.warning(f"Status '{status_name}' is not registered.")
                return False
            return self._evaluate_status(status_name)

    def _check_not_status(self, name):
        """Raises ValueError if ``name`` is already used by a status."""
        if name in self._statuses:
            raise ValueError(f"'{name}' is already registered as a status.")

    def _register_background_condition(self, condition_name, interface, start_on_status, timeout, timeout_is_fatal):
        """Registers a condition set by a worker thread, plus its '<name>_timeout' condition if timeout is set."""
        with self._lock:
            self._check_not_status(condition_name)
            if timeout is not None:
                self._check_not_status(f'{condition_name}_timeout')
            if start_on_status is not None and start_on_status not in self._statuses:
                raise ValueError(f"start_on_status '{start_on_status}' is not a registered status.")
            self._conditions[condition_name] = {'value': None, 'interface': interface}  # Initialize condition value as None
            if timeout is not None:
                self._conditions[f'{condition_name}_timeout'] = {'value': False, 'interface': interface}
                if timeout_is_fatal:
                    self.add_condition_to_status('timeout', f'{condition_name}_timeout')

    def _should_stop(self):
        return self._stop_event.is_set() or not rclpy.ok()

    def _wait_for_status_quietly(self, status_name, poll_interval=0.1):
        """Blocks until the status is True. Returns False if the monitor stops first."""
        while not self._should_stop():
            if self.get_status(status_name):
                return True
            time.sleep(poll_interval)
        return False

    def _get_action_client(self, action_name, action_type):
        """Returns the shared ActionClient for this action, creating it on first use."""
        key = (action_name, action_type)
        with self._lock:
            client = self._action_clients.get(key)
            if client is None:
                client = ActionClient(self.node, action_type, action_name)
                self._action_clients[key] = client
            return client

    def _execute_goal(self, client, goal, deadline, feedback_callback=None, cancel_after=None):
        """Sends one goal and waits for it to end.

        ``deadline`` is a ``time.monotonic()`` value or None. Waiting is done
        by polling futures, which the executor thread completes.

        Returns:
            tuple: ``(goal_handle, result_response, cancel_sent)``. The
            response is None if the goal was rejected. ``cancel_sent`` is True
            if ``cancel_after`` passed and a cancel request was sent.

        Raises:
            TimeoutError: If the deadline passes. An accepted goal is canceled first.
            MonitorStopped: If the monitor shuts down. An accepted goal is canceled first.
        """
        def check_deadline():
            if self._should_stop():
                raise MonitorStopped("EpisodeMonitor shut down while waiting for an action goal.")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for the action goal.")

        def wait_for(future):
            while not future.done():
                check_deadline()
                time.sleep(0.01)
            return future.result()

        # wait_for_server() polls in 0.25 s steps, so short waits keep the deadline accurate.
        while True:
            check_deadline()
            wait = 0.25 if deadline is None else max(0.0, min(0.25, deadline - time.monotonic()))
            if client.wait_for_server(timeout_sec=wait):
                break

        goal_handle = wait_for(client.send_goal_async(goal, feedback_callback=feedback_callback))
        if not goal_handle.accepted:
            return goal_handle, None, False

        result_future = goal_handle.get_result_async()
        accepted_at = time.monotonic()
        cancel_sent = False
        try:
            while not result_future.done():
                check_deadline()
                if cancel_after is not None and not cancel_sent and time.monotonic() - accepted_at >= cancel_after:
                    goal_handle.cancel_goal_async()
                    cancel_sent = True
                time.sleep(0.01)
        except (TimeoutError, MonitorStopped):
            # Stop the goal so a moving robot does not keep going after the test gives up.
            try:
                goal_handle.cancel_goal_async()
            except Exception as e:
                self._logger.warning(f"Could not cancel action goal: {e!r}")
            raise
        return goal_handle, result_future.result(), cancel_sent

    def _action_outcome(self, condition_name, goal_handle, response, cancel_sent,
                        value_check, feedback_check, feedback_passed):
        """Decides an action condition's value once its goal has ended."""
        log = self.node.get_logger()
        if not goal_handle.accepted:
            log.error(f"[{condition_name}] Goal was rejected.")
            return False
        ok_statuses = {GoalStatus.STATUS_SUCCEEDED}
        if cancel_sent:
            ok_statuses.add(GoalStatus.STATUS_CANCELED)
        if response.status not in ok_statuses:
            log.error(f"[{condition_name}] Goal ended with status {response.status}.")
            return False
        if value_check is not None:
            try:
                if not value_check(response.result):
                    return False
            except Exception as e:
                log.error(f"[{condition_name}] value_check raised: {e!r}")
                return False
        if feedback_check is not None and not feedback_passed.is_set():
            log.error(f"[{condition_name}] No feedback passed feedback_check.")
            return False
        return True

    def _depends_on(self, name, target):
        """True if ``name`` is ``target`` or a status that depends on it. Call with the lock held."""
        stack, seen = [name], set()
        while stack:
            current = stack.pop()
            if current == target:
                return True
            if current in seen or current not in self._statuses:
                continue
            seen.add(current)
            stack.extend(self._statuses[current]['conditions'])
        return False

    def _evaluate_status(self, status_name):
        """Evaluates a status. Call with the lock held.

        Registration keeps the status graph acyclic, so the recursion ends.
        """
        status = self._statuses[status_name]
        if len(status['conditions']) == 0:
            return False  # A status with no conditions is considered always False

        resolved_values = []
        for cond in status['conditions']:
            if cond in self._statuses:
                # Cache the nested status value so get_condition() can report it
                self._conditions[cond]['value'] = self._evaluate_status(cond)
            resolved_values.append(self._conditions[cond]['value'])

        if status['trigger'] == 'ANY':
            return any(resolved_values)
        return all(resolved_values)

    def wait_for_status(self, status_name: str, poll_interval: float = 0.1) -> bool:
        """
        Blocks synchronously until the status becomes True, 'complete' triggers,
        or the episode timeout is exceeded.

        The timeout is measured on the episode clock (see ``set_timeout()``),
        not from the start of this call. With no timeout configured, this
        waits until the status or 'complete' becomes True.

        Returns:
            bool: True if the status was successfully reached, False otherwise.
        """
        while not self.get_status(status_name):
            # 1. Check if an external mechanism or internal logic set 'complete'
            if self.get_status("complete"):
                break

            # 2. Check the episode timeout; this sets 'episode_timeout'
            if self._check_episode_timeout():
                return False
                
            # 3. Yield thread execution to allow rclpy executor thread 
            # or topic callbacks to flush and update data structures
            time.sleep(poll_interval)
            
        # Double check we didn't exit the loop due to a break condition failure
        return self.get_status(status_name)

    def _timeout_remaining(self):
        """Seconds left on the episode clock, or None if no timeout is set."""
        if self._timeout is None:
            return None
        return self._start_time + self._timeout - time.time()

    def _update_episode_timeout(self):
        """Sets 'episode_timeout' once the timeout has passed.

        Reads the clock once, under the lock, so the expiry decision
        and the returned value always agree.

        Returns:
            float | None: Seconds left before the timeout (> 0), 0.0 if it has
            passed, or None if no timeout is set.
        """
        with self._lock:
            remaining = self._timeout_remaining()
            if remaining is None or remaining > 0:
                return remaining
            if not self._conditions['episode_timeout']['value']:
                self.node.get_logger().error(f"Episode timeout of {self._timeout}s exceeded.")
                self._update_condition('episode_timeout', True)
            return 0.0

    def _check_episode_timeout(self):
        """Sets 'episode_timeout' once the timeout has passed. Returns True if it has."""
        return self._update_episode_timeout() == 0.0

    def _update_condition(self, condition_name, value):
        """
        Updates the value of a condition and checks if the associated status is triggered.
        """
        with self._lock:
            self._conditions[condition_name]['value'] = value
        self._logger.info(f"Condition '{condition_name}' updated: {value}.")

    def _setup_subscription(self, condition_name, topic_name, msg_type, value_check=None):
        """
        Sets up a subscription to a topic and returns a function that checks for the desired condition.
        """
        sub = self.node.create_subscription(
            msg_type, 
            topic_name, 
            lambda msg: self._update_condition(condition_name, value_check(msg) if value_check else True),
            10
        )

        return sub

    def _setup_client(self,
            condition_name, 
            service_name, 
            srv_type,
            srv_req,
            value_check=None,
            period: float = 1.0,
            start_on_status: str = None,
            timeout: float = None
        ):
        """
        Sets up a service client that periodically calls the service and updates the condition based on the response.
        """
        client = self.node.create_client(
            srv_type, 
            service_name
        )
        
        def service_poll_worker():
            """Background thread that periodically calls the service and updates the condition status."""
            
            worker_start_time = None

            def check_timeout_breach():
                if timeout is not None and (time.time() - worker_start_time) > timeout:
                    self.node.get_logger().error(f"[{condition_name}] Master timeout of {timeout}s exceeded.")
                    # Explicitly fail the condition so the test state knows it timed out
                    self._update_condition(condition_name, False)
                    self._update_condition(f'{condition_name}_timeout', True)  # Set the timeout flag
                    return True
                return False
            
            if start_on_status:
                # Wait until the specified status is triggered before starting the service calls
                while rclpy.ok() and not self._stop_event.is_set():
                    if self.get_status(start_on_status):
                        worker_start_time = time.time()
                        break
                    time.sleep(0.1)
            else:
                worker_start_time = time.time()
            
            # Wait for the service to become available
            while rclpy.ok() and not self._stop_event.is_set():
                if check_timeout_breach():
                    return
                if client.wait_for_service(timeout_sec=1.0):
                    break

            # Periodically call the service and check the response
            while rclpy.ok() and not self._stop_event.is_set():
                if check_timeout_breach():
                    return
                start_time = time.time()
                # Before making the service call, check if the condition has already been met to avoid unnecessary calls
                if self.get_condition(condition_name):
                    break

                req = srv_req() if callable(srv_req) else srv_req

                future = client.call_async(req)
                
                timeout_limit = 5.0
                while rclpy.ok() and not self._stop_event.is_set() and not future.done():
                    if time.time() - start_time > timeout_limit:
                        break
                    time.sleep(0.01) # Cooperatively yield execution slice

                if future.done():
                    try:
                        response = future.result()
                        if value_check is None or value_check(response):
                            self._update_condition(condition_name, True)
                            break
                    except Exception as e:
                        self.node.get_logger().error(f"Service call failed: {e}")
                else:
                    self.node.get_logger().error("Service call timed out")

                elapsed = time.time() - start_time
                time_to_sleep = max(0, period - elapsed)
                time.sleep(time_to_sleep)    
        
        poll_thread = threading.Thread(target=service_poll_worker, daemon=True)
        poll_thread.start()
    

    def _run(self):
        """Internal background loop running the executor.

        Each ``spin_once`` call blocks until a callback is ready, the executor
        is shut down, or the wait times out. The wait lasts at most
        ``SPIN_TIMEOUT_SEC``, and ends early at the episode deadline, so the
        episode timeout fires within ``SPIN_TIMEOUT_SEC`` of expiring unless a
        callback is still running at that moment.
        """
        self._is_running.set()

        while rclpy.ok() and not self._stop_event.is_set():
            wait = self.SPIN_TIMEOUT_SEC

            # Check for episode timeout. The executor keeps spinning after a
            # timeout so callbacks still update conditions.
            # remaining is None (no timeout), 0.0 (expired), or positive, so
            # spin_once() never receives a negative or zero wait.
            remaining = self._update_episode_timeout()
            if remaining:
                wait = min(wait, remaining)

            # Process pending callbacks on the internal node, blocking briefly when idle
            self._executor.spin_once(timeout_sec=wait)


    def shutdown(self):
        """
        Shuts down the internal ROS node and cleans up resources.
        """
        self._stop_event.set()
        
        if hasattr(self, '_executor'):
            self._executor.shutdown()
            
        if hasattr(self, '_spin_thread') and self._spin_thread.is_alive():
            self._spin_thread.join(timeout=1.0)
            
        # Clean up the node itself
        if hasattr(self, 'node'):
            self.node.destroy_node()
