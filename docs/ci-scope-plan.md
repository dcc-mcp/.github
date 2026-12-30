# Shared CI scope planner

The planner is a lightweight Linux job. It returns a plan, not a build system.
Call it using reviewed, immutable revisions of the organization workflow and policy:

```yaml
jobs:
  scope:
    uses: dcc-mcp/.github/.github/workflows/ci-scope-plan.yml@REVIEWED_SHA
    with:
      policy-ref: REVIEWED_SHA
      profile: cross-platform-native
```

A caller keeps its existing checks and consumes the outputs. A docs-only plan
runs the required docs/repository checks without allocating a native runner.
A Rust-affected plan lists workspace packages plus reverse dependents; the
native target list remains the repository's supported platforms. An unknown
path, missing graph, non-provable diff or shared build input selects full.
Use the `windows-host` profile only for products that do not support macOS.

Manual, tag and release-please validation select full by default. A release
caller must use `force-full: true` and keep its exact-artifact acceptance.
The scope output cannot authorize publication or replace native tests.
Do not expose new profiles by editing a PR-local policy; review changes in the
central contract. Existing check names and required gate semantics must remain
valid on skipped job branches.

The policy starts conservatively: only positively identified prose paths and
Rust member source changes narrow the run. Add repository-specific rules only
after demonstrating actual inputs/exclusions and dynamic tests. Shipped skills,
build scripts, settings, dependencies and generated metadata require distinct
rules; unknown implies full rather than skipped. The tool reads a tested Git
tree, not an API list that may be truncated, and includes both sides of renames.

Rollout: pilot a single consumer on a normal PR, compare scope and actual job
durations, then generate pinned thin callers via the existing repository
contract tooling. Native candidate artifact reuse belongs to the existing
release gate, not this planner. See dcc-mcp/dcc-mcp-core#3196.
