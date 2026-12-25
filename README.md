<p align="center">
  <a href="profile/README.md">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="profile/dcc-mcp-wordmark-dark.svg">
      <img src="profile/dcc-mcp-wordmark-light.svg" alt="DCC-MCP" width="252" align="middle">
    </picture>
  </a>
</p>

# .github

Organization-level defaults and shared automation for the [dcc-mcp](https://github.com/dcc-mcp) organization.

## Install the CLI

Install the standalone `dccmcp` CLI from the [dcc-mcp-cli](https://github.com/dcc-mcp/dcc-mcp-cli)
repository. Its installer puts `dccmcp` on `PATH` and creates `dcc-mcp-cli` as a
compatibility alias for existing scripts. The shared runtime contracts and
libraries remain in `dcc-mcp-core`; the CLI follows its own release line.

Linux and macOS:

```bash
curl -fL https://raw.githubusercontent.com/dcc-mcp/dcc-mcp-cli/main/scripts/install-cli.sh -o install-cli.sh
cat install-cli.sh
sh ./install-cli.sh
```

Windows PowerShell:

```powershell
Invoke-WebRequest https://raw.githubusercontent.com/dcc-mcp/dcc-mcp-cli/main/scripts/install-cli.ps1 -OutFile .\install-cli.ps1
Get-Content -Raw .\install-cli.ps1
& .\install-cli.ps1
```

Verify the installation and enable the gateway and adapter Skills needed for
your DCC applications:

```bash
dccmcp --version
dccmcp list
dccmcp install --help
```

See the [CLI README](https://github.com/dcc-mcp/dcc-mcp-cli#install) and the
[agent guide](https://dcc-mcp.github.io/agents) for current installers,
self-update commands, and application-specific setup. `dccmcp marketplace search`
and `dccmcp marketplace install <package_name> --dcc <dcc_name>` add optional
Skills from the official catalog. Existing `dcc-mcp-cli` automation can keep
using the compatibility alias after switching its installation source to the
CLI repository.

## CI cost pilot

See the [CI cost pilot](docs/ci-cost-pilot.md) for change-based PR checks, release coverage, and the rollout criteria.

## Release integrity

A GitHub release and the matching PyPI upload are produced by two separate steps, so a
release can exist on GitHub while the package never reaches PyPI. The release-integrity
gate compares the two for the configured repository/package pairs.

`.github/workflows/release-integrity.yml` closes that gap: for every repository/package
pair it compares the newest GitHub release tag (leading `v` stripped) against
`https://pypi.org/pypi/<package>/json` and **fails on a mismatch**.

- `release-integrity.yml` - the reusable check (`workflow_call` + `workflow_dispatch`).
- `release-integrity-nightly.yml` - runs the check daily over the built-in manifest,
  including `dcc-mcp-core`, `dcc-mcp-server` and `dcc-mcp-core-semantic`. The list is
  the configured sweep, not an automatically discovered inventory of every PyPI project.
  The manifest is written out twice, as the `repositories`
  default of **both** the `workflow_call` and the `workflow_dispatch` inputs in
  `release-integrity.yml`; update **both** copies and keep them identical, because the
  nightly schedule only reads the `workflow_call` one.
- `scripts/check_release_integrity.py` - the comparison itself; it can be run locally.

A mismatch is tolerated (reported as a warning instead of a failure) when the release was
published less than `grace_minutes` ago, because a PyPI upload lands a few minutes after
the GitHub release, or when PyPI is already ahead of the newest stable release, which is
normal for a pre-release upload. Everything else fails.

### Running it locally

```bash
python scripts/check_release_integrity.py \
  --repository dcc-mcp/dcc-mcp-maya --package dcc-mcp-maya

python scripts/check_release_integrity.py --manifest '[
  {"repository": "dcc-mcp/dcc-mcp-core",
   "packages": ["dcc-mcp-core", "dcc-mcp-server", "dcc-mcp-core-semantic"]}
]'
```

Exit codes: `0` consistent, `1` inconsistent, `2` the check could not run.

### Using it from another repository

```yaml
jobs:
  release-integrity:
    uses: dcc-mcp/.github/.github/workflows/release-integrity.yml@main
    with:
      repositories: '[{"repository":"dcc-mcp/dcc-mcp-maya","packages":["dcc-mcp-maya"]}]'
      grace_minutes: "30"
```

Omit `repositories` to use the configured built-in manifest. It is not an
automatically discovered list of every PyPI-publishing repository. Set `strict: true`
to fail on tolerated mismatches as well.

`tests/test_release_integrity_manifest.py` asserts the two copies stay identical, so a
half-applied manifest edit fails the Profile contract workflow instead of silently
leaving the nightly gate on an outdated list.

## Release CI gate

Release integrity answers "did the release reach PyPI?". This gate answers the question
that comes *before* the merge: **has CI actually run for this release pull request?**

Those are not the same question, and the second one is harder than it looks. A pull
request whose CI is parked in GitHub's manual approval queue has **no check runs at
all**: `gh pr checks` prints nothing, `statusCheckRollup` is empty (or one all-`null`
entry), and `mergeable` is `MERGEABLE`. Nothing tells you CI is waiting — it looks
exactly like a pull request that has no CI. A release window that trusts `mergeable`
then publishes a version no CI ever validated, which is how `dcc-mcp-premiere` v0.6.2
shipped.

The runs behind this are all authored by `github-actions[bot]`: release-please opens
the pull request with `secrets.GITHUB_TOKEN`, GitHub does not treat that bot as a
trusted collaborator, so its `pull_request` runs go to the approval queue. The same
branch pushed from an account with write access runs immediately — which is why some
repositories never see this. `dcc-mcp-houdini` proves the fix: its `release.yml` passes
`secrets.PERSONAL_ACCESS_TOKEN`, so its release pull requests are authored by a real
collaborator and their CI runs at once.

A second silent shape is worse, because it inverts the signal. Merging a pull request
that still has a run in the approval queue makes GitHub flip that run to
`conclusion=failure` — **while it still has zero jobs**. So "CI is red" on a release
pull request frequently means "an approval request was invalidated by the merge", not
"a test failed". Treating it as red is as wrong as treating it as green, and it sends
the next reader looking for a test failure that does not exist.

`scripts/check_release_ci_gate.py` considers run status, conclusion and job counts,
rather than relying on the conclusion alone. It returns one of four verdicts:

| Verdict | Meaning | Mergeable |
|---|---|---|
| `green` | at least one job ran and no run was classified as pending or unsuccessful | yes |
| `red` | a run executed jobs and had an unsuccessful conclusion | no |
| `pending` | a run has not finished yet | no |
| `no_evidence` | no job ran, an approval is pending, or an unsuccessful run had zero jobs | no |

`no_evidence` carries a reason: `awaiting_approval` (a run sits in the approval queue),
`approval_invalidated` (an unsuccessful zero-job run), or `no_runs` (no run produced
a job). For example, a passing CI run plus a cancelled zero-job E2E run gives
`no_evidence`.

The check does not establish that every expected suite ran. A suite that never
triggered has no run object, and a successful zero-job run can coexist with a
successful run that has jobs while the verdict is `green`. A per-repository list of
expected suites and stronger per-run evidence checks would be needed to close those
gaps. Do not read `green` as proof that every suite or every existing run produced
jobs and passed.

### Sweeping the open release pull requests

This is what a release window runs before merging anything:

```bash
python scripts/check_release_ci_gate.py --open-prs
python scripts/check_release_ci_gate.py --open-prs --repositories dcc-mcp/dcc-mcp-maya,dcc-mcp/dcc-mcp-nuke
```

### Deciding one pull request

```bash
python scripts/check_release_ci_gate.py --pr dcc-mcp/dcc-mcp-premiere#19
```

The verdict is always against the **exact head commit**, never the merge commit. When
the pull request is already merged the report also shows the push runs of the merge
commit, as labelled context: it tells you whether an already-published release has to
be rolled back, and it is never a substitute for the head-commit verdict.

### Listing the parked runs

```bash
python scripts/check_release_ci_gate.py --org dcc-mcp --format json
```

Add `--approve` to approve the parked runs the sweep finds. It is off by default:
approving only lets an already-queued run execute, but it is a live action and should
be deliberate.

Exit codes: `0` no finding, `1` at least one finding at or above `--fail-on`
(default `no_evidence`), `2` the check could not be performed.

### Running it from a repository

- `release-ci-gate.yml` - the reusable check (`workflow_call` + `workflow_dispatch`).
- `release-ci-gate-nightly.yml` - sweeps every open release pull request in the
  organization once a day and **fails** on any `no_evidence` verdict, so a parked run
  stops being silent.

```yaml
jobs:
  release-ci-gate:
    uses: dcc-mcp/.github/.github/workflows/release-ci-gate.yml@main
```

### Removing the cause

The gate stops the merge; it does not stop the queue. To stop runs from parking in the
first place, give release-please a token that belongs to an account with write access
instead of `secrets.GITHUB_TOKEN`:

```yaml
- uses: googleapis/release-please-action@v5
  with:
    token: ${{ secrets.PERSONAL_ACCESS_TOKEN }}
```

That is the single change that removes the failure mode, and it is per-repository:
`dcc-mcp-houdini` already works this way. Until every repository does, the gate is what
keeps a parked run from being read as "no CI, therefore fine".

## Repository contract

Two machine-readable contracts share one checker, `scripts/check_repo_contract.py`, which
loads whichever one you point `--contract` at. The rules and their severities live in the
JSON under `contract/`, never in the script.

| Contract | Ids | Applies to | Docs |
|---|---|---|---|
| `contract/repo_contract.json` | `R0xx` | every repository | [docs/repo-contract.md](docs/repo-contract.md) |
| `contract/adapter_contract.json` | `A0xx` | repositories listed in `contract/adapter_repositories.json` | [docs/adapter-contract.md](docs/adapter-contract.md) |

### Adapter contract

The 2026-10-02 sample of 50 Python package repositories had converged on nothing: five
spellings of the Install SOP report's `schema_version` field, three `line-length` values,
a 54-patch spread of `dcc-mcp-core` floors, and 6 of 50 with a pre-commit config. The
adapter contract turns that into a gate.

- `adapter-contract-nightly.yml` - sweeps every repository in
  `contract/adapter_repositories.json` once a day, with `--profile strict --fail-on error`,
  so baseline errors block regressions and advisory findings form the stock-take list.
- `contract/adapter_contract.json` - the rules. `A001` (no reference to Core's deprecated
  `INSTALL_SOP_SCHEMA_VERSION`) and `A003` (a declared Core dependency pins a lower bound)
  are errors in `baseline`; `A002`, `A004`, `A005` and `A006` are warnings in `strict`.

`A001` is an error from day one because every existing reference already sits behind a
`try/except ImportError` fallback, so deleting it needs no Core floor bump. Which fix applies
depends on what the value means, and the two cases need opposite edits: where the value is the
schema *artifact revision* only the name is deprecated, so rename it to
`INSTALL_SOP_SCHEMA_REVISION`; where the value feeds a report's `schema_version`, or is a
vestigial import, delete the reference and read the field from
`install_sop_report_schema_version()`. What is never allowed is a rename that only makes the
gate go green: where the value reaches a report's `schema_version`, that keeps the artifact
revision flowing into a field the schema pins at `1`, which is the defect
PIP-4047/4048/4049/4050/4051 fixed one repository at a time. The full rule, with the counts per
case, is in [docs/adapter-contract.md](docs/adapter-contract.md).

Run it locally against any adapter:

```bash
python scripts/check_repo_contract.py \
  --root /path/to/dcc-mcp-maya \
  --contract contract/adapter_contract.json \
  --profile strict --format text
```

## Profile contract

`profile/README.md` is the organization profile. `profile-contract.yml` validates it on
every change, and `scripts/check_profile_contract.py` is the check behind it.

## Dependency automation (Renovate preset)

`default.json` defines the shared organization-wide [Renovate](https://docs.renovatebot.com/)
preset (`github>dcc-mcp/.github`, also reachable explicitly via
`github>dcc-mcp/.github//.github/renovate-preset.json`).

### What the preset covers

- **High-priority internal ecosystem updates (`groupName: "dcc-mcp ecosystem"`)**:
  tracks Rust, PyPI, npm, and Git dependencies matching `dcc-mcp-core`, `dcc-mcp-*`,
  `dcc-buddy*`, `dcc-cua*`, `ipckit`, `auroraview*`, and `@auroraview/*` with
  `schedule: ["at any time"]` and `prPriority: 10` in dedicated pull requests rather than
  batching them with weekly third-party updates.
- **Cross-repository regex `customManagers`**:
  - `config/sidecars.json` (`**/sidecars.json`): tracks `"repository"` + `"releaseTag"`
    pairs against `github-releases` (for example `dcc-mcp/dcc-mcp-core`,
    `dcc-mcp/dcc-mcp-cli`, and `dcc-mcp/dcc-buddy` sidecar binaries in
    `dcc-mcp-desktop`).
  - `Cargo.toml` (`**/Cargo.toml`): tracks `git = "https://github.com/(dcc-mcp/...|loonghao/...)", tag = "v..."`
    pins against `github-tags` (for example `dcc-mcp-core` workspace crates consumed by
    `dcc-mcp-cli`).
- **Grouped third-party minor/patch updates**:
  groups `cargo`, `pep621` / `pip_requirements`, `npm`, `github-actions`, and `pre-commit`
  minor/patch bumps with `automerge: true` (`automergeType: "pr"`).

### Inheriting the preset in downstream repositories

Add `renovate.json` at the repository root of any `dcc-mcp` adapter, CLI, desktop, or
core repository:

```json
{
  "$schema": "https://docs.renovatebot.com/renovate-schema.json",
  "extends": [
    "config:recommended",
    "github>dcc-mcp/.github"
  ]
}
```

Repositories with extra constraints can append repository-specific `ignorePaths` or
`packageRules` (for example `crates/workspace-hack/Cargo.toml` or Python 3.7 runner guards
in `dcc-mcp-core`). Pair `renovate.json` with `.github/dependabot.yml` (weekly schedule,
grouped minor/patch updates) so GitHub's native security and ecosystem graph stays active
even in forks or environments without the Renovate GitHub App enabled.
