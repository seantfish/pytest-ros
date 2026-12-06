"""Sphinx configuration for the pytest-ros documentation."""

from importlib.metadata import PackageNotFoundError, version as _pkg_version

project = "pytest-ros"
author = "Sean Fish"
copyright = "Sean Fish"

# The version comes from the installed package (hatch-vcs derives it from git tags).
try:
    release = _pkg_version("pytest-ros")
except PackageNotFoundError:
    release = "unknown"
version = release

extensions = [
    "myst_parser",
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.intersphinx",
    "sphinx.ext.viewcode",
]

source_suffix = {".rst": "restructuredtext", ".md": "markdown"}
exclude_patterns = ["_build"]

# rclpy and ROS message packages come from a ROS installation, not PyPI.
# Mock them so the API reference builds without ROS.
autodoc_mock_imports = [
    "rclpy",
    "sensor_msgs",
    "action_msgs",
]
autodoc_member_order = "bysource"
autodoc_typehints = "description"

myst_heading_anchors = 3

intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "pytest": ("https://docs.pytest.org/en/stable", None),
}

html_theme = "furo"
html_title = f"pytest-ros {release}"
