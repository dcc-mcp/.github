## Summary

<!-- Describe what changed and why. Keep the change focused on one task. -->

Fixes #<!-- issue number (required for non-release, non-bot, non-docs PRs) -->

## Verification

- [ ] Tests/checks run for the modified scope (paste key command + result).

## Base Freshness & Hygiene

- [ ] Branch started from the latest remote base (`git fetch origin <base>`).
- [ ] Rebased on demand if `behind_by > 50` or conflicting (if `behind_by > 150`, re-apply onto a fresh branch from latest `origin/<base>`).
- [ ] Diff is clean and focused (no stale snapshot/baseline commits, `<= 120` files and `<= 15,000` changed lines unless explicitly approved).
