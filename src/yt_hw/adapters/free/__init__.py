"""Free-mode page execution plane.

Free mode is deliberately separate from the default bounded homework pipeline:
it has no policy gate, attempt ledger, confirmation or reconciliation. It only
provides a visible browser session, generic page primitives and a local working
journal for an Agent acting on explicit user instructions.
"""
