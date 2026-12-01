# Security policy

Werkstudent Board is a personal project meant to run on your own machine. The full board has no login,
so **don't expose it to the internet**: anyone who can reach it could upload CVs and use your Gemini quota.
For a public demo, use the read-only `DEMO_MODE=1` described in [operations](docs/operations.md#public-demo).

## Reporting a vulnerability

Please report security issues privately through
[GitHub's private vulnerability reporting](https://github.com/jmohitz/werkstudent-board/security/advisories/new)
rather than in a public issue. You can expect a reply within a week.

## Secrets

API keys belong only in the git-ignored `.env` file (see `.env.example`). If you accidentally commit a key,
revoke it at the provider straight away. Removing it from git history is not enough.
