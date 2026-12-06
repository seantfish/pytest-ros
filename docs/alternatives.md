# Alternatives

Other ways to test ROS 2 systems. Which one fits depends on whether you want
Python or C++, a live system or isolated nodes, and who writes the tests.

## Official ROS 2 frameworks

- [`launch_testing`](https://github.com/ros2/launch): The standard ROS 2 integration test runner. It uses `generate_test_description()` and `unittest.TestCase` (with `ActiveTests` and `PostShutdownTests`) to launch nodes, assert on stdout and stderr (`proc_output`), and check exit codes (`assertExitCodes`).
- [`launch_pytest`](https://github.com/ros2/launch): The official pytest plugin counterpart to `launch_testing`. It replaces the `unittest` boilerplate with pytest fixtures for launching a `LaunchDescription`, and keeps pytest marks, filtering, and tracebacks.
- `ament_cmake_pytest`, `ament_cmake_gtest`, `ament_cmake_gmock`: The colcon and CMake hooks that run plain pytest (Python) or GoogleTest and GoogleMock (C++) tests during `colcon test`.

## Other pytest and Python frameworks

- [`ros2-easy-test`](https://github.com/felixdivo/ros2-easy-test): A decorator-based Python framework (`@with_single_node`, `@with_launch_file`). It provides a `ROS2TestEnvironment` with mailbox-style topic assertions, service calls, and action client helpers.
- [`ros2_test_compose`](https://github.com/will-44/ros2_test_compose): A ROS 2 package that generates `launch_testing` integration tests from a YAML file, for black-box topic, service, and action tests.

## Sources

This list was compiled with Gemini (Hydrogen Medium). The existence of each
linked project was checked against its repository or package index. The
descriptions have not been independently verified, so check each project's own
documentation before relying on them.
