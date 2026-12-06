"""Fixtures for unit tests that run without a ROS installation."""

import json
import os
import signal
import stat
import sys
from pathlib import Path

import psutil
import pytest

from pytest_ros import monitor as monitor_module
from support.fake_ros import (
    FakeActionClient,
    FakeExecutor,
    FakeGoalStatus,
    FakeNode,
    FakeRclpy,
    wait_until,
)

FAKE_ROS2_SOURCE = Path(__file__).parent.parent / "support" / "fake_ros2.py"


class FakeRos2:
    """Handle for the fake ``ros2`` executable installed on ``PATH``."""

    def __init__(self, directory, monkeypatch):
        self.directory = directory
        self.record = directory / "argv.jsonl"
        self.events = directory / "events.txt"
        self.ready = directory / "ready.json"
        self._monkeypatch = monkeypatch

    def mode(self, mode):
        self._monkeypatch.setenv("FAKE_ROS2_MODE", mode)

    def calls(self, expected=1, timeout=5.0):
        """Argument lists received by ``ros2``, waiting for ``expected`` calls."""
        def read():
            if not self.record.exists():
                return []
            return [json.loads(line) for line in self.record.read_text().splitlines()]
        wait_until(lambda: len(read()) >= expected, timeout=timeout)
        return read()

    def wait_ready(self, timeout=10.0):
        assert wait_until(self.ready.exists, timeout=timeout), "fake ros2 did not start"
        return json.loads(self.ready.read_text())

    def signal_events(self):
        return self.events.read_text().splitlines() if self.events.exists() else []


@pytest.fixture
def fake_ros2(tmp_path, monkeypatch):
    """Put a fake ``ros2`` first on ``PATH`` and return a handle to its records."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "ros2"
    script.write_text(f"#!{sys.executable}\n" + FAKE_ROS2_SOURCE.read_text())
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    handle = FakeRos2(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_ROS2_RECORD", str(handle.record))
    monkeypatch.setenv("FAKE_ROS2_EVENTS", str(handle.events))
    monkeypatch.setenv("FAKE_ROS2_READY", str(handle.ready))
    handle.mode("exit")
    return handle


@pytest.fixture
def reap_leftovers():
    """Collect PIDs a test started and SIGKILL any that are still alive afterwards.

    Keeps a failing cleanup test from leaving sleeping processes behind.
    """
    pids = []
    yield pids
    for pid in pids:
        try:
            psutil.Process(pid).send_signal(signal.SIGKILL)
        except psutil.NoSuchProcess:
            pass


@pytest.fixture
def fake_rclpy(monkeypatch):
    """Patch the monitor module to use in-memory rclpy fakes."""
    rclpy = FakeRclpy()
    rclpy.init()
    executors = []

    def make_executor():
        executor = FakeExecutor()
        executors.append(executor)
        return executor

    monkeypatch.setattr(FakeNode, "service_behaviors", {})
    monkeypatch.setattr(FakeNode, "action_behaviors", {})
    monkeypatch.setattr(monitor_module, "ActionClient", FakeActionClient, raising=False)
    monkeypatch.setattr(monitor_module, "GoalStatus", FakeGoalStatus, raising=False)
    monkeypatch.setattr(monitor_module, "rclpy", rclpy, raising=False)
    monkeypatch.setattr(monitor_module, "Node", FakeNode, raising=False)
    monkeypatch.setattr(monitor_module, "SingleThreadedExecutor", make_executor, raising=False)
    rclpy.executors = executors
    return rclpy


@pytest.fixture
def make_monitor(fake_rclpy):
    """Factory for ``EpisodeMonitor`` instances backed by fakes; shuts them down after the test."""
    monitors = []

    def make(name="test_monitor", timeout=None):
        monitor = monitor_module.EpisodeMonitor(name=name, timeout=timeout)
        monitors.append(monitor)
        return monitor

    yield make
    for monitor in monitors:
        monitor.shutdown()
