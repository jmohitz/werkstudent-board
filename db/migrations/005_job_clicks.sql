-- Postings opened from the board, so the chat can suggest the ones not looked at yet
CREATE TABLE IF NOT EXISTS job_clicks (
    job_id           BIGINT PRIMARY KEY REFERENCES jobs (id) ON DELETE CASCADE,
    clicks           INT NOT NULL DEFAULT 1,
    first_clicked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_clicked_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
