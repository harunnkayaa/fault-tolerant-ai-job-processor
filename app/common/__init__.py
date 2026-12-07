"""Shared contract between API, worker and tooling.

Owned by the orchestrator. Agents MUST NOT change this package on their own;
they request changes via the agent board (.agents/board.md) or a message to the orchestrator.
"""
