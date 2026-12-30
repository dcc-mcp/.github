import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[1] / "scripts" / "plan_ci_scope.py"
spec = importlib.util.spec_from_file_location("plan_ci_scope", MODULE)
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)
POLICY = planner.load_policy()


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write("Cargo.toml", '[workspace]\nmembers=["crates/*"]\n')
        for name in ("leaf", "client", "unrelated"):
            self.write(f"crates/{name}/Cargo.toml", f'[package]\nname="{name}"\n')
        self.write("Cargo.lock", """
version = 4
[[package]]
name = "leaf"
version = "0.1.0"
[[package]]
name = "client"
version = "0.1.0"
dependencies = ["leaf"]
[[package]]
name = "unrelated"
version = "0.1.0"
""")

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def plan(self, paths, profile="cross-platform-native", force=False):
        return planner.plan(self.root, paths, profile, POLICY, force)

    def test_caller_generator_never_guesses_a_pin(self):
        revision = "a" * 40
        for profile in POLICY["profiles"]:
            for force in (False, True):
                with self.subTest(profile=profile, force=force):
                    caller = planner.caller_snippet(POLICY, revision, profile, force)
                    expected = (
                        f"  scope:\n    uses: {POLICY['caller']['workflow']}@{revision}\n"
                        f"    with:\n      policy-ref: {revision}\n      profile: {profile}\n"
                        f"      force-full: {POLICY['caller']['force_full_values']['always' if force else 'non_pr']}\n"
                    )
                    self.assertEqual(caller, expected)
        for pin, profile in (("main", "windows-host"), ("a" * 39, "windows-host"), (revision, "unknown")):
            with self.subTest(pin=pin, profile=profile), self.assertRaises(ValueError):
                planner.caller_snippet(POLICY, pin, profile)

    def test_positive_docs_only(self):
        got = self.plan(["README.md", "docs/guide/intro.md"])
        self.assertEqual(got, {"scope": "docs", "docs": True, "native_targets": [], "packages": []})

    def test_rust_reverse_dependencies(self):
        got = self.plan(["docs/guide.md", "crates/leaf/src/lib.rs"])
        self.assertEqual(got["scope"], "rust-affected")
        self.assertEqual(got["packages"], ["client", "leaf"])
        self.assertEqual(got["native_targets"], ["linux", "windows", "macos"])
        self.assertTrue(got["docs"])

    def test_protected_or_unknown_changes(self):
        for paths in (
            [".github/workflows/ci.yml"], ["Cargo.lock"], ["docs/.vitepress/config.ts"],
            ["docs/examples/SKILL.md"], ["AGENTS.md"], ["unknown.data"], ["docs/guide.md", "python/a.py"],
            ["crates/leaf/build.rs"], ["crates/missing/src/lib.rs"], [], None,
        ):
            with self.subTest(paths=paths):
                self.assertEqual(self.plan(paths)["scope"], "full")

    def test_missing_dependency_metadata_does_not_skip(self):
        (self.root / "Cargo.lock").unlink()
        self.assertEqual(self.plan(["crates/leaf/src/lib.rs"])["scope"], "full")

    def test_windows_host_never_schedules_mac(self):
        self.assertEqual(self.plan(None, "windows-host")["native_targets"], ["linux", "windows"])
        self.assertEqual(self.plan(["crates/leaf/src/lib.rs"], "windows-host")["native_targets"], ["linux", "windows"])

    def test_force_full_and_release_events(self):
        self.assertEqual(self.plan(["README.md"], force=True)["scope"], "full")

    def test_actual_git_rename_both_sides_and_tag_full(self):
        def git(*args):
            return planner.git(self.root, *args).decode().strip()
        git("init", "-q")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        self.write("crates/leaf/src/lib.rs", "fn x() {}")
        git("add", ".")
        git("commit", "-qm", "base")
        base = git("rev-parse", "HEAD")
        (self.root / "docs").mkdir()
        git("mv", "crates/leaf/src/lib.rs", "docs/renamed.md")
        git("commit", "-qm", "rename")
        head = git("rev-parse", "HEAD")
        event = {"ref": "refs/heads/main", "before": base, "after": head}
        paths = planner.paths_for_event(self.root, "push", event, head, POLICY)
        self.assertEqual(set(paths), {"crates/leaf/src/lib.rs", "docs/renamed.md"})
        self.assertEqual(self.plan(paths)["scope"], "rust-affected")
        event["ref"] = "refs/tags/v1.0.0"
        self.assertIsNone(planner.paths_for_event(self.root, "push", event, head, POLICY))

    def test_explicit_pr_label_and_release_branch_full(self):
        def git(*args):
            return planner.git(self.root, *args).decode().strip()
        git("init", "-q")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        self.write("README.md", "base")
        git("add", ".")
        git("commit", "-qm", "base")
        head = git("rev-parse", "HEAD")
        for ref, labels in [("release-please--main", []), ("docs", [{"name": "ci:macos"}])]:
            event = {"pull_request": {"head": {"ref": ref}, "labels": labels}}
            self.assertIsNone(planner.paths_for_event(self.root, "pull_request", event, head, POLICY))


if __name__ == "__main__":
    unittest.main()
