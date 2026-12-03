# Agent instructions

## Public-facing content

`README.md`, docstrings, and anything else published to PyPI or GitHub are read by users with their own setups. Write them for a typical ROS 2 user, not for the maintainer's machine.

- `README.md` should be short and provide a brief overview of the library's purpose and installation. Documentation should otherwise be in `docs`.
- Use standard tooling in user instructions: `python3 -m venv` and `pip`. Don't use `uv`, `pyenv`, distrobox, or other personal tools unless the project itself requires them.
- Don't include details from the maintainer's environment (OS, paths, shell setup, local tool preferences).
- Agent or editor rules about the local environment (for example "use uv") apply to commands you run while working, not to documentation you write.

## Style

American English is expected.

## Architecture

### Principles

Follow the principles below as closely as possible. When compromises are necessary, request clarification following a trade-off summary.

- Loose coupling: minimize dependencies between modules
- Don't repeat yourself: avoid redundant code within the codebase
- Keep it simple, stupid: do not make complex solutions to problems which can be solved with straightforward solutions
- Separation of concerns: divide programs into distinct sections by functionality
- Reduce cognitive load: avoid files exceeding 1000 lines of code while maintaining reasonable line lengths
- Least astonishment: new code should follow existing patterns, and existing architectural deficiencies should be noted for refactor as a separate concern
- Chesterton's Fence: prior to reorganizing or refactoring, identify the reason that code may have been written in a particular way and present this for review

### Specific Guidance

Keep monitoring functionality decoupled from the `pytest` runner and other subsystems so it can be used standalone or extracted later:

- Core monitoring modules must not depend on `pytest` (e.g., no `pytest.fail()`, `pytest.skip()`, or fixture/marker assumptions). Signal outcomes via return values, exceptions, or logging.
- Keep `pytest` integration (fixtures, markers, hooks, test reporting) isolated in the plugin layer.
- Avoid tight coupling between monitoring, process management, and recording; pass explicit interfaces (such as an `rclpy` node) rather than importing across modules.

## Unattended Session Safety Guard

- Create `<target_directory>/COLCON_IGNORE` only when the session is explicitly identified as unattended or autonomous by the user or system. If the session is explicitly unattended, write `AUTONOMOUS_RUN` into the file so reviewers can identify why it was added.

- A normal user request is an interactive session, even if the user may not reply again. The presence of any user message in the conversation means the session is interactive. This also applies to delegated and review agents: they must inherit the parent agent's interactive/unattended status and must not create `COLCON_IGNORE` on their own.

## Git Commits
- **Attribution**: Never add `Co-authored-by` trailers to commit messages for AI assistance. Use `Assisted-by: AGENT_NAME:MODEL_VERSION` (i.e. `kiro-ide:claude-opus-5.5`) instead when AI assistance was involved.
