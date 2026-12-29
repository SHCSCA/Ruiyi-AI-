-- Owner migration. Run in one transaction before enabling the new timer.
-- Only the two calendar checks change. The receipt trigger, primary key,
-- append-only guard, grants, earlier D+15 rows and every publication survive.
SET LOCAL lock_timeout = '2500ms';
DO $calendar$
BEGIN
    IF NOT (current_database() = 'ruiyi' OR current_database() ~ '^test_[a-z0-9_]+$')
       OR NOT pg_try_advisory_xact_lock(hashtextextended('ruiyi:gotonovo-us:focus-publication/1',0))
    THEN
        RAISE EXCEPTION 'recheck migration unavailable';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_trigger WHERE tgrelid='v6.focus_recheck'::regclass
                   AND tgname='focus_immutable' AND tgenabled IN ('A','O'))
       OR NOT EXISTS (SELECT FROM pg_trigger WHERE tgrelid='v6.focus_recheck'::regclass
                      AND tgname='focus_recheck_binding' AND tgenabled IN ('A','O'))
    THEN
        RAISE EXCEPTION 'missing recheck safeguards';
    END IF;
    ALTER TABLE v6.focus_recheck
        DROP CONSTRAINT focus_recheck_checkpoint_check,
        DROP CONSTRAINT focus_recheck_check,
        ADD CONSTRAINT focus_recheck_checkpoint_check
            CHECK (checkpoint BETWEEN 0 AND 15 OR checkpoint IN (30,60)),
        ADD CONSTRAINT focus_recheck_check
            CHECK (isfinite(checked_at)
                   AND run_day=(checked_at AT TIME ZONE 'America/Los_Angeles')::date
                   AND run_day-report_date BETWEEN 1 AND 60
                   AND (checkpoint=0 OR run_day-report_date=checkpoint));
END;
$calendar$;
