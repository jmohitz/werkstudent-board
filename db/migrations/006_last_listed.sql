-- Company career pages keep a role open for months: the day its feed last listed it, so it only
-- expires once the company has taken it down
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS last_listed DATE;
