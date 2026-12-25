"""Custom exceptions raised by the accounting service layer.

Callers (routes, CLI commands, other services) should catch these
specifically rather than a bare Exception, so a genuine bug elsewhere in
the request doesn't get silently mistaken for a deliberate accounting
rejection.
"""


class AccountingError(Exception):
    """Base class for all accounting-engine errors."""


class UnbalancedJournalEntryError(AccountingError):
    """Raised when sum(debit) != sum(credit) for a proposed journal entry.
    This should be IMPOSSIBLE to hit via the service layer's own callers
    (billing, payments, expenses) — if it ever fires, it means a caller
    tried to bypass the service layer's line-building logic directly."""

    def __init__(self, total_debit, total_credit):
        self.total_debit = total_debit
        self.total_credit = total_credit
        super().__init__(
            f"Journal entry is not balanced: total debit {total_debit} != total credit {total_credit}"
        )


class LedgerAccountNotFoundError(AccountingError):
    """Raised when a referenced Chart of Accounts ledger doesn't exist (or
    doesn't belong to the expected society — cross-tenant ledger references
    are always a bug, never a legitimate use case)."""


class InvalidJournalLineError(AccountingError):
    """Raised when a single line is malformed — e.g. both a debit and a
    credit amount set, or neither, or a negative amount."""
