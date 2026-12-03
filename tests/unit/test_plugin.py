"""Plugin discovery, loading with and without ROS, and ROS context ownership (issue #6).

Each test runs a separate pytest session in a subprocess with the installed
plugin auto-loaded through its ``pytest11`` entry point. ``rclpy`` is either
blocked, so importing it raises ImportError even when ROS is sourced, or
replaced by the fake in ``tests/support/fake_ros.py``, which logs each
``init`` and ``shutdown`` to a file.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from support.fake_ros import wait_until

UNTRACKED_IMPORT = (
    "no issue yet: video_recorder's `msg: Image` annotations raise NameError "
    "at import time when ROS is missing"
)

TESTS_DIR = Path(__file__).parent.parent

FAKE_RCLPY = {
    "rclpy/__init__.py": (
        "import os\n"
        "from support.fake_ros import FakeRclpy\n"
        "_rclpy = FakeRclpy(os.environ['FAKE_RCLPY_LOG'])\n"
        "init, ok, shutdown, create_node = _rclpy.init, _rclpy.ok, _rclpy.shutdown, _rclpy.create_node\n"
    ),
    "rclpy/node.py": "from support.fake_ros import FakeNode as Node\n",
    "rclpy/executors.py": "from support.fake_ros import FakeExecutor as SingleThreadedExecutor\n",
    "rclpy/action.py": "from support.fake_ros import FakeActionClient as ActionClient\n",
    "action_msgs/__init__.py": "",
    "action_msgs/msg.py": "from support.fake_ros import FakeGoalStatus as GoalStatus\n",
}
BLOCKED_RCLPY = {"rclpy/__init__.py": "raise ImportError('rclpy is blocked for this test')\n"}


class Session:
    """Runs an inner pytest session against a chosen rclpy."""

    def __init__(self, pytester, monkeypatch, rclpy_files):
        self.pytester = pytester
        self.log = pytester.path / "rclpy.log"
        site = pytester.mkdir("site")
        for relative, text in rclpy_files.items():
            path = site / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(site), str(TESTS_DIR)]))
        monkeypatch.setenv("FAKE_RCLPY_LOG", str(self.log))
        monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
        monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)

    def run(self, *args):
        return self.pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)

    def rclpy_events(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture
def without_ros(pytester, monkeypatch):
    return Session(pytester, monkeypatch, BLOCKED_RCLPY)


@pytest.fixture
def with_fake_ros(pytester, monkeypatch):
    return Session(pytester, monkeypatch, FAKE_RCLPY)


# Discovery.

def test_plugin_registers_fixtures_through_entry_point(without_ros):
    result = without_ros.run("--fixtures")
    assert result.ret == 0
    for fixture in ("ros_context", "ros_process_manager", "ros_monitor"):
        result.stdout.fnmatch_lines([f"{fixture}*"])


def test_plugin_can_be_disabled(without_ros, pytester):
    pytester.makepyfile("def test_plain(): pass")
    result = without_ros.run("-p", "no:pytest_ros")
    result.assert_outcomes(passed=1)


# Fixtures with a working rclpy.

def test_ros_context_owns_one_context_per_session(with_fake_ros, pytester):
    pytester.makepyfile("""
        import rclpy

        def test_one(ros_context):
            assert rclpy.ok()

        def test_two(ros_context):
            assert rclpy.ok()
    """)
    with_fake_ros.run().assert_outcomes(passed=2)
    assert with_fake_ros.rclpy_events() == ["init", "shutdown"]


def test_ros_monitor_fixture_spins_and_shuts_down(with_fake_ros, pytester):
    pytester.makepyfile("""
        import threading

        def test_monitor(ros_monitor):
            ros_monitor.register_condition("goal")
            ros_monitor.register_status("success", ["goal"])
            ros_monitor.set_timeout(10.0)
            threading.Timer(0.1, ros_monitor._update_condition, ("goal", True)).start()
            assert ros_monitor.wait_for_status("success", poll_interval=0.02)
            assert ros_monitor.node.name == "episode_monitor"
    """)
    with_fake_ros.run().assert_outcomes(passed=1)
    assert with_fake_ros.rclpy_events() == ["init", "shutdown"]


def test_ros_process_manager_fixture_terminates_processes(with_fake_ros, pytester, fake_ros2, reap_leftovers):
    fake_ros2.mode("sleep")
    pytester.makepyfile("""
        import os
        from support.fake_ros import wait_until

        def test_launch(ros_process_manager):
            ros_process_manager.launch("fake_pkg", "fake.launch.py")
            assert wait_until(lambda: os.path.exists(os.environ["FAKE_ROS2_READY"]), timeout=10)
    """)
    with_fake_ros.run().assert_outcomes(passed=1)
    info = fake_ros2.wait_ready()
    reap_leftovers.append(info["pid"])
    assert wait_until(lambda: not _running(info["pid"]))


def _running(pid):
    import psutil
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


# Loading without ROS and context ownership (issue #6).

def test_non_ros_tests_pass_without_ros(without_ros, pytester):
    pytester.makepyfile("def test_plain(): assert True")
    without_ros.run().assert_outcomes(passed=1)


def test_ros_fixture_without_ros_reports_a_clear_reason(without_ros, pytester):
    pytester.makepyfile("def test_needs_ros(ros_monitor): pass")
    result = without_ros.run("-rs")
    assert "NameError" not in result.stdout.str()
    outcomes = result.parseoutcomes()
    assert outcomes.get("skipped") == 1
    result.stdout.fnmatch_lines(["*rclpy*"])


def test_non_ros_session_does_not_initialize_ros(with_fake_ros, pytester):
    pytester.makepyfile("def test_plain(): assert True")
    with_fake_ros.run().assert_outcomes(passed=1)
    assert with_fake_ros.rclpy_events() == []


def test_existing_context_is_reused_and_not_shut_down(with_fake_ros, pytester):
    # The application initializes ROS itself and expects to shut it down.
    pytester.makeconftest("""
        import rclpy

        def pytest_configure(config):
            rclpy.init()

        def pytest_sessionfinish(session):
            with open(rclpy._rclpy._log_path, "a") as f:
                f.write("still ok\\n" if rclpy.ok() else "shut down by plugin\\n")
    """)
    pytester.makepyfile("""
        import rclpy

        def test_uses_ros(ros_context):
            assert rclpy.ok()
    """)
    with_fake_ros.run().assert_outcomes(passed=1)
    assert with_fake_ros.rclpy_events() == ["init", "still ok"]


def test_ros_context_without_ros_is_skipped(without_ros, pytester):
    pytester.makepyfile("""
        def test_needs_ros(ros_context): pass
        def test_plain(): pass
    """)
    result = without_ros.run("-rs")
    result.assert_outcomes(passed=1, skipped=1)
    result.stdout.fnmatch_lines(["*rclpy is not importable*"])


def test_ros_fixtures_share_one_plugin_owned_context(with_fake_ros, pytester):
    pytester.makepyfile("""
        import rclpy
        def test_plain():
            assert not rclpy.ok()
        def test_context(ros_context):
            assert rclpy.ok()
        def test_monitor_and_context(ros_context, ros_monitor):
            assert rclpy.ok()
        def test_monitor(ros_monitor):
            assert rclpy.ok()
    """)
    with_fake_ros.run().assert_outcomes(passed=4)
    assert with_fake_ros.rclpy_events() == ["init", "shutdown"]


def test_context_shut_down_by_test_is_not_shut_down_again(with_fake_ros, pytester):
    pytester.makepyfile("""
        import rclpy
        def test_shuts_down(ros_context):
            rclpy.shutdown()
    """)
    result = with_fake_ros.run()
    result.assert_outcomes(passed=1)
    assert "RuntimeError" not in result.stdout.str()
    assert with_fake_ros.rclpy_events() == ["init", "shutdown"]


# Import without ROS.

def test_core_modules_import_without_ros(without_ros):
    code = "import pytest_ros, pytest_ros.plugin, pytest_ros.process, pytest_ros.monitor; assert not pytest_ros.RCLPY_AVAILABLE"
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.xfail(reason=UNTRACKED_IMPORT, strict=True)
def test_video_recorder_imports_without_ros(without_ros):
    result = subprocess.run(
        [sys.executable, "-c", "import pytest_ros.video_recorder"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
