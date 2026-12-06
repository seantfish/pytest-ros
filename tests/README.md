# pytest-ros test suite

## Layout

- `unit/`: runs without ROS. Uses the in-memory rclpy fakes in `support/fake_ros.py` and a fake `ros2` executable (`support/fake_ros2.py`) placed first on `PATH`. The process tests use real POSIX process groups and signals, so they need Linux.
- `integration/`: needs a sourced ROS 2 environment (Jazzy or newer) with `std_msgs`, `std_srvs`, `sensor_msgs`, and `launch_testing`, all included in `ros-<distro>-ros-base`. These tests carry the `ros` marker and are skipped when `rclpy` cannot be imported.
- `support/`: shared fakes, not tests.

## Running

Without ROS:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e . pytest-cov "coverage>=7.10"
pytest --cov
```

With ROS, from a shell where ROS is sourced:

```bash
source /opt/ros/<distro>/setup.bash
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -e . pytest-cov "coverage>=7.10"
pytest --cov            # everything
pytest -m ros           # integration tests only
pytest -m "not ros"     # unit tests only
```

## Known defects

Tests marked `xfail` reproduce open issues. Each reason names the issue. `xfail_strict` is enabled, so a test that starts passing after a fix fails as `XPASS(strict)`, and its marker must then be removed. To see how each one currently fails, run `pytest --runxfail`.

## Coverage

Coverage settings live in `pyproject.toml`. Branch coverage is enabled, and the pytest subprocesses started by `unit/test_plugin.py` are measured too.
