# pytest-ros

[![CI](https://github.com/seantfish/pytest-ros/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/seantfish/pytest-ros/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pytest-ros)](https://pypi.org/project/pytest-ros/)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fseantfish%2Fpytest-ros%2Fmain%2Fpyproject.toml)](https://github.com/seantfish/pytest-ros/blob/main/pyproject.toml)
[![ROS 2](https://img.shields.io/badge/ROS%202%20CI-Jazzy-22314E)](https://docs.ros.org/en/jazzy/)
[![License](https://img.shields.io/pypi/l/pytest-ros)](https://pypi.org/project/pytest-ros/)

A pytest plugin for integration testing of ROS 2 systems.

Full documentation, including usage guides and the API reference, is at https://seantfish.github.io/pytest-ros/.

## Compatibility

- **Python and ROS:** Python 3.11 or newer, using the interpreter your ROS 2 `rclpy` was built for. That rules out Humble (Python 3.10). CI tests Jazzy (Python 3.12).
- **OS:** Linux. Process management uses POSIX process groups (`os.setsid`, `os.killpg`), so Windows is not supported.

## Dependencies

Provided by your ROS 2 installation, not by PyPI:

- `rclpy`: used by the fixtures and the monitor.
- `sensor_msgs`: used by `VideoRecorder`.
- Any message, service, or launch packages your tests use.

`pip` cannot install these, so they are not listed in the package metadata. Install them with your ROS distribution (for example `sudo apt install ros-<distro>-ros-base`).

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
