"""TriageBot AI service.

Runs retrieval over repository docs and past issues and proposes triage
decisions. Holds no GitHub write credentials: the gateway performs every write,
and only after a human approves it.
"""

__version__ = "0.1.0"
