-- Jobs the pipeline threw away, so later runs don't classify them again (pruned after 30 days)
CREATE TABLE IF NOT EXISTS rejected_jobs (
    job_url     TEXT PRIMARY KEY,
    title       TEXT,
    company     TEXT,
    reason      TEXT NOT NULL,
    rejected_at DATE NOT NULL DEFAULT CURRENT_DATE
);

-- Per run and search term: `new` = jobs no earlier term or run had found. Used to judge which terms earn their time.
CREATE TABLE IF NOT EXISTS term_stats (
    run_date DATE NOT NULL,
    term     TEXT NOT NULL,
    scraped  INT NOT NULL DEFAULT 0,
    new      INT NOT NULL DEFAULT 0,
    kept     INT NOT NULL DEFAULT 0,
    PRIMARY KEY (run_date, term)
);
