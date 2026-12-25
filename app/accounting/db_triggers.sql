-- ============================================================================
-- Database-level double-entry enforcement (PostgreSQL).
--
-- This is DELIBERATELY redundant with the application-layer validation in
-- app/accounting/services.py (create_journal_entry). The app-layer check
-- is the primary guard and gives good error messages; this trigger exists
-- so that even a bug in application code, a direct psql UPDATE, or a
-- future service that forgets to go through create_journal_entry() cannot
-- silently leave the books unbalanced.
--
-- Two layers here:
--   1. The CHECK constraint on journal_items (already defined in the
--      SQLAlchemy model via CheckConstraint — this file just documents the
--      equivalent raw DDL for reference/manual review) blocks a single
--      line from being both a debit and a credit.
--   2. A CONSTRAINT TRIGGER, deferred to end-of-transaction, blocks a
--      transaction from committing if any journal_entries row ends up
--      with sum(debit) != sum(credit) across its journal_items.
--
-- NOTE: SQLite (used for local dev in this project) doesn't support
-- deferred constraint triggers, which is exactly why the primary
-- enforcement lives in the application layer (services.py) rather than
-- here — this file is the PostgreSQL-specific hardening layer for
-- production deployments, applied via a migration or manually:
--     psql $DATABASE_URL -f app/accounting/db_triggers.sql
-- ============================================================================

-- (1) Row-level CHECK — mirrors the SQLAlchemy CheckConstraint on
-- JournalItem.__table_args__; included here so a DBA reviewing the schema
-- doesn't have to go find it in application code.
-- ALTER TABLE journal_items
--     ADD CONSTRAINT ck_journal_item_debit_xor_credit
--     CHECK ((debit_amount > 0 AND credit_amount = 0) OR (credit_amount > 0 AND debit_amount = 0));


-- (2) Entry-level balance check, re-validated on commit.
CREATE OR REPLACE FUNCTION fn_validate_journal_entry_balance()
RETURNS TRIGGER AS $$
DECLARE
    v_journal_entry_id INTEGER;
    v_total_debit NUMERIC(14,2);
    v_total_credit NUMERIC(14,2);
BEGIN
    -- Figure out which journal_entry this trigger fired for, whether the
    -- change was an INSERT, UPDATE, or DELETE of a journal_items row.
    IF TG_OP = 'DELETE' THEN
        v_journal_entry_id := OLD.journal_entry_id;
    ELSE
        v_journal_entry_id := NEW.journal_entry_id;
    END IF;

    SELECT COALESCE(SUM(debit_amount), 0), COALESCE(SUM(credit_amount), 0)
      INTO v_total_debit, v_total_credit
      FROM journal_items
     WHERE journal_entry_id = v_journal_entry_id;

    IF v_total_debit <> v_total_credit THEN
        RAISE EXCEPTION
            'Journal entry % is unbalanced: total debit % does not equal total credit % — transaction rejected.',
            v_journal_entry_id, v_total_debit, v_total_credit
            USING ERRCODE = 'check_violation';
    END IF;

    RETURN NULL; -- result is ignored for AFTER triggers
END;
$$ LANGUAGE plpgsql;

-- Deferred so it only fires at COMMIT time, once ALL lines of a multi-line
-- entry have been inserted — an immediate (non-deferred) trigger would
-- reject the very first line of every entry, since one line alone is
-- never balanced by itself.
DROP TRIGGER IF EXISTS trg_validate_journal_entry_balance ON journal_items;
CREATE CONSTRAINT TRIGGER trg_validate_journal_entry_balance
    AFTER INSERT OR UPDATE OR DELETE ON journal_items
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION fn_validate_journal_entry_balance();
