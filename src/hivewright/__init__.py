"""hivewright: coordination, shared memory and guardrails for teams of AI coding agents on one server.

The tools are plain stdlib scripts (one file per tool) so that hooks, job runners and agents in other containers can
call them by path; `hivewright <command>` is the single front door. See README.md and docs/ARCHITECTURE.md.
"""
__version__ = "0.2.0"
