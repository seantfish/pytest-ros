# Processes

`ros_process_manager.run(package, executable, arguments=None)` runs `ros2 run ...`. `ros_process_manager.launch(package, launch_file, arguments=None)` runs `ros2 launch ...`. Both return a `subprocess.Popen` handle immediately, without waiting for nodes to be ready; use a monitor condition for that. For anything that is not a ROS package, such as a plain Python script, `ros_process_manager.runner([sys.executable, "script.py", ...])` starts the given argument list and tracks it in the same way.

```python
with ros_process_manager.launch("my_bringup", "system.launch.py", ["use_sim_time:=false"]) as proc:
    ...  # test body
```

Leaving the `with` block calls `ros_process_manager.stop_process(proc)`, also when the test body raises. You can call `stop_process()` directly instead.

- Each command runs in its own process group without a shell, so arguments are passed as-is and shell syntax (pipes, redirects, `$VAR`) is not interpreted.
- `stop_process()` sends `SIGTERM` to the whole process group so nodes can shut down cleanly. If the group is still running after the grace period (5 seconds by default, set with `ROSProcessManager(grace_period=...)` or `stop_process(proc, grace_period=...)`), it sends `SIGKILL`. It then reaps the process and stops tracking it. Calling it again, or on a process that already exited, does nothing.
- `terminate_all()`, called at fixture teardown, stops every process group the manager started in the same way, plus any process whose environment carries the manager's `ROS_SESSION_ID`, which catches children that left the group. Processes that `psutil` cannot inspect are skipped.
