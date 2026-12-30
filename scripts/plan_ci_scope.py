"""Derive an affected CI plan with a safe full-validation fallback.

This is a planner, not a runner: consumers decide job implementations and
retain native release verification. Policy lives in contract/ci_plan_policy.json.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib

POLICY_PATH = Path(__file__).resolve().parents[1] / "contract" / "ci_plan_policy.json"


def load_policy():
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8-sig"))
    if policy["schema_version"] != 1:
        raise ValueError("unsupported policy version")
    return policy


def matches(path, patterns):
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, timeout=60)


def paths_for_event(root, name, event, sha, policy):
    """Use the tested tree; both endpoints of renames/deletions are included."""
    if git(root, "rev-parse", "HEAD").decode().strip() != sha:
        raise ValueError("checkout mismatch")
    if name == "pull_request":
        pr = event["pull_request"]
        if pr["head"]["ref"].startswith(policy["release_branch_prefix"]):
            return None
        if {x["name"] for x in pr.get("labels", [])} & set(policy["force_full_labels"]):
            return None
        base = pr["base"]["sha"]
        for parent, expected in (("^1", base), ("^2", pr["head"]["sha"])):
            if git(root, "rev-parse", sha + parent).decode().strip() != expected:
                raise ValueError("unexpected PR merge parent")
    elif name == "push" and event["ref"].startswith("refs/heads/"):
        base = event["before"]
        if not re.fullmatch("[0-9a-f]{40}", base) or base == "0" * 40 or event["after"] != sha:
            return None
        try:
            git(root, "cat-file", "-e", base + "^{commit}")
        except subprocess.CalledProcessError:
            git(root, "fetch", "--no-tags", "--depth=1", "origin", base)
    else:
        return None
    return [x.decode() for x in git(root, "diff", "--no-renames", "--name-only", "-z", base, sha, "--").split(b"\0") if x]


def rust_packages(root, paths, policy):
    """Find changed workspace members and follow all local reverse lock edges."""
    manifest = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))
    workspace = manifest.get("workspace", {})
    manifests = {root / "Cargo.toml"} if "package" in manifest else set()
    for entry in workspace.get("members", []):
        manifests.update(p / "Cargo.toml" for p in root.glob(entry))
    excluded = set(p.resolve() for entry in workspace.get("exclude", []) for p in root.glob(entry))
    mapping = {}
    for f in manifests:
        if f.parent.resolve() in excluded:
            continue
        package = tomllib.loads(f.read_text(encoding="utf-8"))["package"]["name"]
        if package in mapping.values():
            raise ValueError("duplicate workspace package")
        mapping[f.parent.relative_to(root).as_posix()] = package
    locked = tomllib.loads((root / "Cargo.lock").read_text(encoding="utf-8"))["package"]
    graph = {}
    for p in locked:
        if "source" not in p:
            graph.setdefault(p["name"], set()).update(x.split()[0] for x in p.get("dependencies", []))
    if not mapping or not set(mapping.values()) <= graph.keys():
        raise ValueError("incomplete workspace graph")
    changed = set()
    for path in paths:
        candidates = []
        for directory, package in mapping.items():
            prefix = "" if directory == "." else directory + "/"
            if path.startswith(prefix) and path[len(prefix):].split("/")[0] in policy["rust_source_dirs"]:
                candidates.append((len(prefix), package))
        if not path.endswith(".rs") or not candidates:
            return None
        changed.add(max(candidates)[1])
    while True:
        downstream = {n for n, deps in graph.items() if deps & changed}
        if downstream <= changed:
            return sorted(changed & set(mapping.values()))
        changed |= downstream


def plan(root, paths, profile, policy, force=False):
    native = policy["profiles"][profile]
    full = {"scope": "full", "docs": True, "native_targets": native, "packages": []}
    if force or not paths or any(matches(p, policy["full_paths"]) for p in paths):
        return full
    # Treat only positively identified prose paths as docs-only.
    code = [p for p in paths if not matches(p, policy["docs_only_paths"])]
    if not code:
        return {"scope": "docs", "docs": True, "native_targets": [], "packages": []}
    try:
        packages = rust_packages(root, code, policy)
    except (OSError, KeyError, TypeError, ValueError):
        return full
    if packages:
        return {"scope": "rust-affected", "docs": len(code) != len(paths),
                "native_targets": native, "packages": packages}
    return full


def caller_snippet(policy, revision, profile, force=False):
    """Generate one reviewed, literal job; never select or advance a pin."""
    caller = policy["caller"]
    if not re.fullmatch(caller["pin_pattern"], revision):
        raise ValueError("caller revision must be a full lowercase Git SHA")
    if profile not in policy["profiles"]:
        raise ValueError("unknown CI profile")
    force_value = caller["force_full_values"]["always" if force else "non_pr"]
    return (
        "  scope:\n"
        f"    uses: {caller['workflow']}@{revision}\n"
        "    with:\n"
        f"      policy-ref: {revision}\n"
        f"      profile: {profile}\n"
        f"      force-full: {force_value}\n"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path)
    parser.add_argument(
        "--emit-caller", metavar="REVIEWED_SHA",
        help="print a pinned job; do not modify any workflow",
    )
    parser.add_argument("--profile", required=True)
    parser.add_argument("--force-full", action="store_true")
    args = parser.parse_args()
    policy = load_policy()
    if args.profile not in policy["profiles"]:
        parser.error("unknown CI profile")
    if args.emit_caller is not None:
        try:
            print(caller_snippet(policy, args.emit_caller, args.profile, args.force_full), end="")
        except ValueError as exc:
            parser.error(str(exc))
        return
    if args.root is None:
        parser.error("--root is required when planning CI")
    root = args.root.resolve()
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        paths = paths_for_event(root, os.environ["GITHUB_EVENT_NAME"], event, os.environ["GITHUB_SHA"], policy)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"::warning::Cannot prove CI scope ({type(exc).__name__}); running full validation.")
        paths = None
    result = plan(root, paths, args.profile, policy, args.force_full)
    print(json.dumps(result))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with Path(output).open("a", encoding="utf-8") as f:
            print("plan=" + json.dumps(result, separators=(",", ":")), file=f)
            print("scope=" + result["scope"], file=f)
            print("native-targets=" + json.dumps(result["native_targets"]), file=f)
            print("packages=" + json.dumps(result["packages"]), file=f)


if __name__ == "__main__":
    main()
