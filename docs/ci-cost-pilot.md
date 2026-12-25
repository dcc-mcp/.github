# CI cost pilot

Pilot this policy in Desktop and DCC-CUA before adopting it elsewhere. The shared [VX + just toolchain check](../.github/workflows/vx-just-toolchain.yml) already runs on Linux; keep its behavior and pinned caller references unchanged for this trial.

| Change or event | What to run |
| --- | --- |
| PR changes only known documentation paths | Run lightweight documentation checks; do not start native build jobs. |
| Ordinary code PR | Run Linux baseline checks and the Windows smoke tests the repository needs. Run macOS when the diff touches macOS code or shared native code, lockfiles, dependencies, CI routing, packaging, or signing. Treat unknown paths or an unclassifiable diff conservatively; do not classify them as docs-only. |
| Nightly or manual full validation | Keep a way to run the full platform and architecture coverage outside ordinary PRs. |
| Release | Keep the existing full build, package, signing and publication coverage. |

Use a job-level decision instead of workflow-level path filtering for required checks. Keep required check names and failure semantics intact. If the repository already has an always-reported summary check, it should report success only when all selected checks pass; a deliberately omitted platform is different from a selected check that was skipped, cancelled, or failed. Keep fresh validation where the merge commit or release context changes the inputs.

## Measure for one week

- For a one-week baseline and a one-week pilot window, record elapsed macOS runner minutes, the median and p95 time from PR-run creation to completion of required checks, and passing releases over attempted releases. Report released-platform coverage as well; zero release attempts is not evidence that release validation passed.
- Report runs by repository, workflow, event, checkout revision, platform and job purpose. Count retries and cancelled jobs in runner usage. For PR versus main, flag repeated checks only when checkout SHA, toolchain/inputs, platform and check purpose match. PR head SHA alone is not evidence that the synthetic merge commit, squash commit, or release runner tested the same source.
- Replay or verify a docs-only change, an ordinary change, a native/packaging change, and a full dispatch before considering wider rollout. Separate runner usage from billed cost: public standard runners can be free, while private repositories consume included compute. Keep broader rollout opt-in until the pilot demonstrates lower usage without regressing required checks or release coverage.
