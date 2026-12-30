"""Tests for scripts/check_repo_contract.py.

The tests drive the real CLI entry point against throwaway fixture repositories so
that exit codes, severity resolution, and the emitted findings are all covered.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_repo_contract import (  # noqa: E402
    ADAPTER_CONTRACT_PATH,
    DEFAULT_CONTRACT_PATH,
    RULES,
    all_rules,
    Contract,
    main,
    parse_vx_toml,
)

CONTRACT = str(DEFAULT_CONTRACT_PATH)
ADAPTER_CONTRACT = str(ADAPTER_CONTRACT_PATH)
ALL_CONTRACTS = (CONTRACT, ADAPTER_CONTRACT)


def run_cli(root: Path, *args: str, contract: str = CONTRACT) -> tuple[int, list[dict]]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(["--root", str(root), "--contract", contract, "--format", "json", *args])
    payload = stdout.getvalue().strip()
    return code, (json.loads(payload) if payload else [])


class FixtureRepo:
    """A throwaway repository root."""

    def __init__(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)

    def write(self, relative: str, content: str = "x\n") -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def mkdir(self, relative: str) -> Path:
        path = self.root / relative
        path.mkdir(parents=True, exist_ok=True)
        return path

    def symlink(self, relative: str, target: str) -> bool:
        """Create a symlink, returning False when the platform refuses."""
        try:
            (self.root / relative).symlink_to(target)
        except (OSError, NotImplementedError):
            return False
        return True

    def clean(self, **kwargs) -> None:
        """Write the smallest set of files that passes the baseline profile."""
        self.write("AGENTS.md", "# AGENTS\n")
        self.write("README.md", "# repo\n")
        self.write(".gitignore", "target/\n")
        self.write("justfile", "default:\n    @echo ok\n")

    def cleanup(self) -> None:
        self._dir.cleanup()


class ContractTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FixtureRepo()
        self.addCleanup(self.repo.cleanup)

    def ids(self, findings: list[dict]) -> set[str]:
        return {item["rule_id"] for item in findings}

    def severities(self, findings: list[dict], rule_id: str) -> set[str]:
        return {item["severity"] for item in findings if item["rule_id"] == rule_id}


class TestContractFile(ContractTestCase):
    def test_every_rule_has_an_implementation(self) -> None:
        # all_rules(), not RULES: a rule family may live in its own module and
        # be folded in by all_rules() rather than written into RULES directly.
        for path in ALL_CONTRACTS:
            with self.subTest(contract=path):
                contract = Contract.load(Path(path))
                self.assertEqual(set(contract.rules) - set(all_rules()), set())

    def test_every_implementation_is_declared_by_a_contract(self) -> None:
        declared: set[str] = set()
        for path in ALL_CONTRACTS:
            declared |= set(Contract.load(Path(path)).rules)
        self.assertEqual(set(all_rules()) - declared, set())

    def test_the_two_contracts_do_not_share_rule_ids(self) -> None:
        repo_rules = set(Contract.load(Path(CONTRACT)).rules)
        adapter_rules = set(Contract.load(Path(ADAPTER_CONTRACT)).rules)
        self.assertEqual(repo_rules & adapter_rules, set())
        self.assertTrue(repo_rules)
        self.assertTrue(adapter_rules)

    def test_every_rule_ids_are_unique_and_ordered(self) -> None:
        for path in ALL_CONTRACTS:
            with self.subTest(contract=path):
                contract = Contract.load(Path(path))
                ids = [rule["id"] for rule in contract.data["rules"]]
                self.assertEqual(len(ids), len(set(ids)))

    def test_severities_are_normalised(self) -> None:
        for path in ALL_CONTRACTS:
            with self.subTest(contract=path):
                contract = Contract.load(Path(path))
                for rule_id, rule in contract.rules.items():
                    self.assertIn(rule["severity"], {"error", "warning", "notice"}, rule_id)

    def test_every_contract_key_the_checkers_read_is_defined(self) -> None:
        """A threshold the code reads has to exist in one of the contracts.

        contract.value() takes a default, so a key that is misspelled or left
        behind after a rename falls back silently and every test still passes.
        This pins the vocabulary instead: the checkers may only read keys the
        contracts actually declare.
        """
        declared: set[str] = set()
        for path in ALL_CONTRACTS:
            declared |= set(Contract.load(Path(path)).data)

        referenced: set[str] = set()
        for module in (
            Path("scripts/check_repo_contract.py"),
            Path("scripts/adapter_contract_rules.py"),
            Path("scripts/adapter_package_rules.py"),
        ):
            source = (ROOT / module).read_text(encoding="utf-8")
            referenced |= {
                key
                for key, default in re.findall(
                    r'contract\.value\(\s*"([^"]+)"\s*(?:,\s*([^)]*))?\)', source
                )
            }
        self.assertTrue(referenced, "the regex found no contract.value() calls")
        self.assertEqual(referenced - declared, set())

    def test_adapter_contract_baseline_is_enforceable_immediately(self) -> None:
        """The two baseline rules need no Core floor bump to satisfy."""
        contract = Contract.load(Path(ADAPTER_CONTRACT))
        baseline = {
            rule_id for rule_id, rule in contract.rules.items() if "baseline" in rule["profiles"]
        }
        self.assertEqual(baseline, {"A001", "A003", "A007"})
        self.assertEqual(contract.rules["A007"]["severity"], "warning")
        self.assertEqual(contract.rules["A001"]["severity"], "error")
        self.assertEqual(contract.rules["A003"]["severity"], "error")

    def test_line_length_rule_is_a_strict_warning(self) -> None:
        contract = Contract.load(Path(ADAPTER_CONTRACT))
        self.assertEqual(contract.rules["A004"]["severity"], "warning")
        self.assertEqual(contract.rules["A004"]["profiles"], ["strict"])
        self.assertEqual(contract.value("ruff_line_length_target"), 120)

    def test_emit_contract_round_trips(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(main(["--contract", CONTRACT, "--emit-contract"]), 0)
        self.assertEqual(json.loads(stdout.getvalue()), json.loads(Path(CONTRACT).read_text(encoding="utf-8")))

    def test_comma_separated_rule_ids_are_accepted(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\nnode = "latest"\n')
        _, findings = run_cli(
            self.repo.root, "--profile", "strict", "--rule", "R009,R010", "--error-rule", "R009"
        )
        self.assertIn("R009", self.ids(findings))

    def test_bad_contract_path_exits_two(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(main(["--contract", "does-not-exist.json", "--list-rules"]), 2)

    def test_unknown_rule_id_exits_two(self) -> None:
        self.repo.clean()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(main(["--root", str(self.repo.root), "--contract", CONTRACT, "--rule", "R999"]), 2)

    def test_missing_root_exits_two(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(["--root", str(self.repo.root / "nope"), "--contract", CONTRACT])
        self.assertEqual(code, 2)


class TestVxTomlParser(unittest.TestCase):
    def test_reads_tables_comments_and_scalars(self) -> None:
        parsed, unparsed, _ = parse_vx_toml(
            "\n".join(
                [
                    "# leading comment",
                    "[tools]",
                    'just = "latest"   # trailing comment',
                    "node = 22",
                    "python = 3.11",
                    "",
                    "[settings]",
                    "auto_install = true",
                ]
            )
        )
        self.assertEqual(unparsed, [])
        self.assertEqual(parsed["tools"]["just"], "latest")
        self.assertEqual(parsed["tools"]["node"], "22")
        self.assertEqual(parsed["tools"]["python"], "3.11")
        self.assertIs(parsed["settings"]["auto_install"], True)

    def test_keeps_unquoted_versions_as_written(self) -> None:
        parsed, _, _ = parse_vx_toml("[tools]\nrust = 1.90.0\n")
        self.assertEqual(parsed["tools"]["rust"], "1.90.0")

    def test_dotted_sub_table_is_its_own_key(self) -> None:
        parsed, _, _ = parse_vx_toml('[tools.pwsh]\nversion = "7.4.13"\n')
        self.assertEqual(parsed["tools.pwsh"]["version"], "7.4.13")

    def test_reports_unparseable_lines(self) -> None:
        _, unparsed, _ = parse_vx_toml("[tools]\nthis is not toml\n")
        self.assertEqual(len(unparsed), 1)
        self.assertEqual(unparsed[0][0], 2)

    def test_multi_line_string_is_one_value(self) -> None:
        parsed, unparsed, _ = parse_vx_toml(
            "\n".join(
                [
                    "[scripts]",
                    "build = '''",
                    "python packaging/build.py --mode native",
                    "'''",
                    'other = "x"',
                ]
            )
        )
        self.assertEqual(unparsed, [])
        self.assertIn("packaging/build.py", parsed["scripts"]["build"])
        self.assertEqual(parsed["scripts"]["other"], "x")

    def test_escaped_quotes_inside_a_string(self) -> None:
        parsed, unparsed, _ = parse_vx_toml(
            '[env]\nUE_5_ROOT = "C:\\\\Program Files\\\\Epic Games\\\\UE_5.7"\n'
        )
        self.assertEqual(unparsed, [])
        self.assertIn("Epic Games", parsed["env"]["UE_5_ROOT"])

    def test_project_table_is_known(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[project]\nname = "demo"\n\n[tools]\nnode = "22"\n')
        self.assertEqual(run_cli(self.repo.root)[0], 0)

    def test_inline_table_reduces_to_its_version(self) -> None:
        parsed, unparsed, _ = parse_vx_toml(
            '[tools]\nrcedit = { version = "latest", os = ["windows"] }\n'
            'msvc = { version = "14.42", os = ["windows"] }\n'
        )
        self.assertEqual(unparsed, [])
        self.assertEqual(parsed["tools"]["rcedit"], "latest")
        self.assertEqual(parsed["tools"]["msvc"], "14.42")

    def test_inline_table_without_a_version_is_left_alone(self) -> None:
        parsed, _, _ = parse_vx_toml('[tools]\nfoo = { os = ["windows"] }\n')
        self.assertTrue(parsed["tools"]["foo"].startswith("{"))

    def test_project_table_is_known(self) -> None:
        parsed, _, _ = parse_vx_toml('[project]\nname = "demo"\n\n[tools]\nnode = "22"\n')
        self.assertEqual(parsed["project"]["name"], "demo")
        self.assertEqual(parsed["tools"]["node"], "22")

    def test_ignores_array_of_tables_headers(self) -> None:
        # Not supported, but it must not be reported as a value line either.
        _, unparsed, _ = parse_vx_toml("[[bin]]\nname = \"vx\"\n")
        self.assertEqual([line for _, line in unparsed], ["[[bin]]"])

    def test_records_the_line_of_every_table_and_key(self) -> None:
        _, _, positions = parse_vx_toml(
            "\n".join(
                [
                    "# leading comment",
                    "[tools]",
                    'just = "latest"',
                    "",
                    "[scripts]",
                    'ci = "just ci"',
                ]
            )
        )
        self.assertEqual(positions["tools"], 2)
        self.assertEqual(positions["tools.just"], 3)
        self.assertEqual(positions["scripts"], 5)
        self.assertEqual(positions["scripts.ci"], 6)

    def test_a_multi_line_entry_points_at_its_first_line(self) -> None:
        _, _, positions = parse_vx_toml(
            "\n".join(["[scripts]", "build = '''", "python build.py", "'''", 'x = "y"'])
        )
        self.assertEqual(positions["scripts.build"], 2)
        # The continuation lines are part of `build`, so the next entry starts
        # after the closing delimiter rather than on the line after the key.
        self.assertEqual(positions["scripts.x"], 5)


class TestProfiles(ContractTestCase):
    def test_baseline_runs_the_mechanical_rules(self) -> None:
        # R007 joined the baseline: per-entry judging means every finding is a
        # task defined twice, so it needs no opt-in to be trustworthy.
        self.repo.clean()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(main(["--root", str(self.repo.root), "--contract", CONTRACT, "--profile", "baseline", "--list-rules"]), 0)
        self.assertEqual(
            set(line.split()[0] for line in stdout.getvalue().strip().splitlines()),
            {"R001", "R002", "R003", "R004", "R005", "R007"},
        )

    def test_strict_runs_every_rule(self) -> None:
        self.repo.clean()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            main(["--root", str(self.repo.root), "--contract", CONTRACT, "--profile", "strict", "--list-rules"])
        self.assertEqual(
            len(stdout.getvalue().strip().splitlines()),
            len(Contract.load(Path(CONTRACT)).rules),
        )

    def test_clean_fixture_passes_strict_with_zero_findings(self) -> None:
        self.repo.clean()
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 0, findings)
        self.assertEqual(findings, [], findings)

    def test_error_rule_promotes_a_warning(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\nnode = "latest"\n')
        _, baseline = run_cli(self.repo.root, "--profile", "strict", "--rule", "R009")
        self.assertEqual(self.severities(baseline, "R009"), {"warning"})
        code, promoted = run_cli(
            self.repo.root, "--profile", "strict", "--rule", "R009", "--error-rule", "R009"
        )
        self.assertEqual(self.severities(promoted, "R009"), {"error"})
        self.assertEqual(code, 1)

    def test_fail_on_warning_turns_warnings_green_to_red(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\nnode = "latest"\n')
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict", "--rule", "R009")[0], 0)
        code, _ = run_cli(
            self.repo.root, "--profile", "strict", "--rule", "R009", "--fail-on", "warning"
        )
        self.assertEqual(code, 1)

    def test_fail_on_none_never_fails(self) -> None:
        self.repo.clean()
        self.repo.write("coverage.json", "{}")
        self.assertEqual(run_cli(self.repo.root, "--fail-on", "none")[0], 0)

    def test_skip_rule_removes_a_finding(self) -> None:
        self.repo.clean()
        self.repo.write("coverage.json", "{}")
        self.assertEqual(run_cli(self.repo.root)[0], 1)
        self.assertEqual(run_cli(self.repo.root, "--skip-rule", "R001")[0], 0)


class TestR001Artifacts(ContractTestCase):
    def test_flags_known_artifacts(self) -> None:
        self.repo.clean()
        self.repo.write("coverage.json", "{}")
        self.repo.write("audit-result.json", "{}")
        self.repo.write("clippy_check.txt", "")
        self.repo.write("module.rcgu.o", "")
        code, findings = run_cli(self.repo.root)
        self.assertEqual(code, 1)
        self.assertIn("R001", self.ids(findings))
        self.assertEqual(len(findings), 4)

    def test_ignores_artifacts_below_the_root(self) -> None:
        self.repo.clean()
        self.repo.write("target/module.o", "")
        self.assertEqual(run_cli(self.repo.root)[0], 0)

    def test_coveragerc_is_configuration_not_an_artifact(self) -> None:
        self.repo.clean()
        self.repo.write(".coveragerc", "[run]\n")
        self.assertEqual(run_cli(self.repo.root)[0], 0)

    def test_message_names_the_gitignore_fix(self) -> None:
        self.repo.clean()
        self.repo.write("coverage.json", "{}")
        _, findings = run_cli(self.repo.root, "--format", "json")
        self.assertIn(".gitignore", findings[0]["message"])


class TestR002JustfileCase(ContractTestCase):
    def test_capital_justfile_is_an_error(self) -> None:
        self.repo.clean()
        (self.repo.root / "justfile").unlink()
        self.repo.write("Justfile", "default:\n")
        code, findings = run_cli(self.repo.root)
        self.assertEqual(code, 1)
        self.assertIn("R002", self.ids(findings))

    def test_lowercase_justfile_passes(self) -> None:
        self.repo.clean()
        self.assertNotIn("R002", self.ids(run_cli(self.repo.root)[1]))

    def test_dot_justfile_passes(self) -> None:
        self.repo.clean()
        (self.repo.root / "justfile").unlink()
        self.repo.write(".justfile", "default:\n")
        self.assertEqual(run_cli(self.repo.root)[0], 0)


class TestR003AgentsMd(ContractTestCase):
    def test_missing_agents_md_fails(self) -> None:
        self.repo.clean()
        (self.repo.root / "AGENTS.md").unlink()
        code, findings = run_cli(self.repo.root)
        self.assertEqual(code, 1)
        self.assertIn("R003", self.ids(findings))


class TestR004VxToml(ContractTestCase):
    def test_unparseable_line_is_an_error(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", "[tools]\nthis is not toml\n")
        code, findings = run_cli(self.repo.root)
        self.assertEqual(code, 1)
        self.assertEqual(self.severities(findings, "R004"), {"error"})

    def test_unknown_table_is_a_warning(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", "[nonsense]\nfoo = \"bar\"\n")
        code, findings = run_cli(self.repo.root)
        self.assertEqual(code, 0)
        self.assertEqual(self.severities(findings, "R004"), {"warning"})

    def test_sub_table_of_a_known_table_is_accepted(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\nnode = "22"\n\n[tools.pwsh]\nversion = "7.4.13"\n')
        self.assertEqual(run_cli(self.repo.root)[0], 0)

    def test_repository_without_vx_toml_passes(self) -> None:
        self.repo.clean()
        self.assertEqual(run_cli(self.repo.root)[0], 0)


class TestR005ToolPins(ContractTestCase):
    def test_accepts_numeric_channels_and_latest(self) -> None:
        self.repo.clean()
        self.repo.write(
            "vx.toml",
            '[tools]\nrust = "1.95"\npython = 3.12\nnode = "22"\njust = "latest"\nfoo = "stable"\n',
        )
        self.assertEqual(run_cli(self.repo.root)[0], 0)

    def test_rejects_a_bare_channel_name(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\nrust = "nightly-2026-01-01"\n')
        code, findings = run_cli(self.repo.root)
        self.assertEqual(code, 1)
        self.assertIn("R005", self.ids(findings))

    def test_unquoted_versions_are_read_as_written(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", "[tools]\npython = 3.11\n")
        self.assertEqual(run_cli(self.repo.root)[0], 0)

    def test_accepts_a_delegation_sentinel_on_its_own_tool(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\nrust = "rustup-managed"\n')
        self.assertEqual(run_cli(self.repo.root)[0], 0)

    def test_sentinel_is_not_accepted_on_another_tool(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\npython = "rustup-managed"\n')
        code, findings = run_cli(self.repo.root)
        self.assertEqual(code, 1)
        self.assertIn("R005", self.ids(findings))


class TestR006RootAllowlist(ContractTestCase):
    def test_unknown_top_level_file_warns(self) -> None:
        self.repo.clean()
        self.repo.write("scratch-notes.md", "hello\n")
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 0)
        self.assertEqual(self.severities(findings, "R006"), {"warning"})

    def test_stray_report_is_an_error_even_in_the_soft_rule(self) -> None:
        self.repo.clean()
        self.repo.write("MIGRATION_SUMMARY.md", "# summary\n")
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 1)
        self.assertEqual(self.severities(findings, "R006"), {"error"})

    def test_stray_root_python_script_is_an_error(self) -> None:
        self.repo.clean()
        self.repo.write("bootstrap_maya.py", "print('hi')\n")
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 1)
        self.assertEqual(findings[0]["path"], "bootstrap_maya.py")

    def test_build_config_python_files_are_allowed(self) -> None:
        self.repo.clean()
        self.repo.write("noxfile.py", "import nox\n")
        self.repo.write("setup.py", "from setuptools import setup\n")
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)

    def test_deprecated_entry_warns_with_a_migration_hint(self) -> None:
        self.repo.clean()
        self.repo.write(".travis.yml", "language: python\n")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        r006 = [item for item in findings if item["rule_id"] == "R006"]
        self.assertEqual(self.severities(r006, "R006"), {"warning"})
        self.assertIn("deprecated", r006[0]["message"])

    def test_allow_extra_silences_a_known_exception(self) -> None:
        self.repo.clean()
        self.repo.write("brand", "")
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)
        self.repo.write("scratch-notes.md", "hello\n")
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)
        self.assertEqual(
            run_cli(self.repo.root, "--profile", "strict", "--allow-extra", "scratch-notes.md")[0],
            0,
        )

    def test_git_directory_is_never_reported(self) -> None:
        self.repo.clean()
        self.repo.mkdir(".git")
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)


class TestR007ScriptsVsJustfile(ContractTestCase):
    def r007(self, findings) -> list[dict]:
        return [item for item in findings if item["rule_id"] == "R007"]

    def test_forwarding_to_just_is_reported(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[scripts]\nci = "just ci"\nother = "vx just lint"\n')
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 1)
        found = self.r007(findings)
        self.assertEqual(len(found), 2)
        self.assertTrue(all("forwards to" in item["message"] for item in found))

    def test_forwarding_survives_leading_whitespace_and_a_block(self) -> None:
        self.repo.clean()
        self.repo.write(
            "vx.toml",
            '[scripts]\n'
            'block = """\n'
            "    just docs\n"
            '"""\n'
            'indented = "   just fmt   "\n',
        )
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.r007(findings)), 2)

    def test_sharing_a_recipe_name_is_reported(self) -> None:
        self.repo.clean()
        self.repo.write("justfile", "lint:\n    @echo lint\n")
        self.repo.write("vx.toml", '[scripts]\nlint = "uvx ruff check ."\n')
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 1)
        found = self.r007(findings)
        self.assertEqual(len(found), 1)
        self.assertIn("shares the name", found[0]["message"])

    def test_dash_and_underscore_are_the_same_recipe(self) -> None:
        self.repo.clean()
        self.repo.write("justfile", "test-cov:\n    @echo cov\n")
        self.repo.write("vx.toml", '[scripts]\ntest_cov = "pytest --cov"\n')
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.r007(findings)), 1)

    def test_unrelated_entry_next_to_a_justfile_is_allowed(self) -> None:
        """The whole point of per-entry judging: a real entry point is kept."""
        self.repo.clean()
        self.repo.write(
            "vx.toml",
            '[env]\nUE_ROOT = "C:/ue"\n\n'
            '[scripts]\nbuild-ue = "RunUAT.bat BuildPlugin ${UE_ROOT}"\n',
        )
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 0)
        self.assertEqual(self.r007(findings), [])

    def test_scripts_without_a_justfile_are_allowed(self) -> None:
        self.repo.clean()
        (self.repo.root / "justfile").unlink()
        self.repo.write("vx.toml", '[scripts]\ncheck = "prek run --all-files"\n')
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 0)
        self.assertEqual(self.r007(findings), [])

    def test_empty_scripts_table_is_not_reported(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", "[scripts]\n")
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)

    def test_promoted_to_error_it_fails_the_run(self) -> None:
        # R007 is an error on both profiles, so it fails without an override.
        self.repo.clean()
        self.repo.write("vx.toml", '[scripts]\nci = "just ci"\n')
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 1)
        self.assertEqual(run_cli(self.repo.root, "--profile", "baseline")[0], 1)

    def test_demoted_to_warning_it_passes_the_run(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[scripts]\nci = "just ci"\n')
        code, findings = run_cli(
            self.repo.root, "--profile", "baseline", "--warn-rule", "R007"
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.severities(self.r007(findings), "R007"), {"warning"})

    def test_reports_the_line_of_each_entry(self) -> None:
        # With 42 entries in one repository, naming the file 42 times is
        # unusable; the finding has to point at the entry.
        self.repo.clean()
        self.repo.write(
            "vx.toml",
            '[tools]\npython = "3.12"\n\n'
            '[scripts]\nlint = "uvx ruff check ."\nci = "just ci"\ntest = "just test"\n',
        )
        self.repo.write("justfile", "lint:\n    @echo lint\n")
        _code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(
            sorted(item["path"] for item in self.r007(findings)),
            ["vx.toml:5", "vx.toml:6", "vx.toml:7"],
        )

    def test_a_multi_line_entry_reports_its_first_line(self) -> None:
        self.repo.clean()
        self.repo.write(
            "vx.toml",
            "[scripts]\nrun = '''\n    just build\n'''\nkeep = \"prek run\"\n",
        )
        _code, findings = run_cli(self.repo.root, "--profile", "strict")
        found = self.r007(findings)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["path"], "vx.toml:2")


class TestR008AgentsDerived(ContractTestCase):
    def test_hand_maintained_copy_warns(self) -> None:
        self.repo.clean()
        self.repo.write("CLAUDE.md", "# hand written\n")
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 0)
        self.assertEqual(self.severities(findings, "R008"), {"warning"})

    def test_symlink_to_agents_md_passes(self) -> None:
        self.repo.clean()
        if not self.repo.symlink("CLAUDE.md", "AGENTS.md"):
            self.skipTest("symlinks are not permitted on this platform")
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)

    def test_symlink_to_somewhere_else_warns(self) -> None:
        self.repo.clean()
        self.repo.write("OTHER.md", "# other\n")
        if not self.repo.symlink("CLAUDE.md", "OTHER.md"):
            self.skipTest("symlinks are not permitted on this platform")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertIn("R008", self.ids(findings))

    def test_generated_file_with_provenance_marker_passes(self) -> None:
        self.repo.clean()
        self.repo.write(
            "CLAUDE.md",
            "<!-- generated from AGENTS.md by `vx ai setup`; do not edit -->\n# CLAUDE\n",
        )
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)

    def test_committed_ide_directory_warns(self) -> None:
        self.repo.clean()
        self.repo.mkdir(".claude")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        r008 = [item for item in findings if item["rule_id"] == "R008"]
        self.assertTrue(r008)
        self.assertIn(".claude", r008[0]["path"])

    def test_listed_ide_directories_warn_when_real_directories(self) -> None:
        entries = (
            ".agent_context",
            ".aider",
            ".codex",
            ".continue",
            ".gemini",
            ".kimi",
            ".monica",
            ".multica",
        )
        for name in entries:
            with self.subTest(entry=name):
                repo = FixtureRepo()
                try:
                    repo.clean()
                    repo.mkdir(name)
                    _, findings = run_cli(repo.root, "--profile", "strict")
                    r008 = [item for item in findings if item["rule_id"] == "R008"]
                    self.assertEqual([item["path"] for item in r008], [name])
                    self.assertEqual(self.severities(findings, "R008"), {"warning"})
                finally:
                    repo.cleanup()

    def test_listed_ide_directory_symlinks_are_not_reported(self) -> None:
        entries = (
            ".agent_context",
            ".aider",
            ".codex",
            ".continue",
            ".gemini",
            ".kimi",
            ".monica",
            ".multica",
        )
        for name in entries:
            with self.subTest(entry=name):
                repo = FixtureRepo()
                try:
                    repo.clean()
                    target = repo.root / "shared_target"
                    target.mkdir()
                    if not repo.symlink(name, str(target)):
                        self.skipTest("symlinks are not permitted on this platform")
                    _, findings = run_cli(repo.root, "--profile", "strict")
                    self.assertNotIn("R008", self.ids(findings))
                finally:
                    repo.cleanup()


class TestR009LatestPins(ContractTestCase):
    def test_latest_on_a_build_toolchain_warns(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\nnode = "latest"\ncmake = "latest"\n')
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 0)
        r009 = [item for item in findings if item["rule_id"] == "R009"]
        self.assertEqual({item["message"].split()[1] for item in r009}, {"node", "cmake"})

    def test_latest_is_tolerated_on_the_allowlist(self) -> None:
        self.repo.clean()
        self.repo.write("vx.toml", '[tools]\njust = "latest"\nuv = "latest"\nmaturin = "latest"\n')
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)


class TestR010LlmsTxt(ContractTestCase):
    def test_generator_without_llms_txt_warns(self) -> None:
        self.repo.clean()
        self.repo.write("scripts/generate_llms_txt.py", "print('gen')\n")
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 0)
        self.assertIn("R010", self.ids(findings))

    def test_generator_with_llms_txt_passes(self) -> None:
        self.repo.clean()
        self.repo.write("scripts/generate_llms_txt.py", "print('gen')\n")
        self.repo.write("llms.txt", "# repo\n")
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)

    def test_no_generator_needs_no_llms_txt(self) -> None:
        self.repo.clean()
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)

    def test_justfile_recipe_counts_as_a_generator(self) -> None:
        self.repo.clean()
        self.repo.write("justfile", "default:\n    @echo ok\n\nllms-txt:\n    python scripts/gen.py\n")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertIn("R010", self.ids(findings))


class TestR011TrackedAgentDirs(ContractTestCase):
    def test_tracked_file_under_agent_dir_fails(self) -> None:
        self.repo.clean()
        self.repo.write(".claude/settings.json", "{}\n")
        code, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(code, 1)
        r011 = [item for item in findings if item["rule_id"] == "R011"]
        self.assertEqual([item["path"] for item in r011], [".claude/settings.json"])

    def test_whole_skill_tree_is_reported(self) -> None:
        self.repo.clean()
        self.repo.write(".kimi/skills/code-review/SKILL.md", "# skill\n")
        self.repo.write(".kimi/skills/code-review/scripts/collect_pr_context.py", "x\n")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertEqual(
            sorted(item["path"] for item in findings if item["rule_id"] == "R011"),
            [
                ".kimi/skills/code-review/SKILL.md",
                ".kimi/skills/code-review/scripts/collect_pr_context.py",
            ],
        )

    def test_empty_agent_dir_is_not_reported(self) -> None:
        self.repo.clean()
        self.repo.mkdir(".claude")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertNotIn("R011", self.ids(findings))

    def test_directory_warning_moves_to_r008_when_the_dir_is_empty(self) -> None:
        """R008 warns on an empty agent dir; R011 takes over once files exist."""
        self.repo.clean()
        self.repo.mkdir(".claude")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertIn("R008", self.ids(findings))
        self.assertNotIn("R011", self.ids(findings))

        self.repo.write(".claude/settings.json", "{}\n")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        self.assertIn("R011", self.ids(findings))
        self.assertNotIn("R008", self.ids(findings))

    def test_files_outside_agent_dirs_are_untouched(self) -> None:
        self.repo.clean()
        self.repo.write("skills/code-review/SKILL.md", "# skill\n")
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)

    def test_findings_are_capped(self) -> None:
        self.repo.clean()
        for index in range(25):
            self.repo.write(f".cursor/skills/s{index}/SKILL.md", "# s\n")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        r011 = [item for item in findings if item["rule_id"] == "R011"]
        self.assertEqual(len(r011), 21)
        summaries = [item for item in r011 if "more" in item["message"]]
        self.assertEqual(len(summaries), 1)
        self.assertIn("5 more", summaries[0]["message"])

    def test_baseline_profile_stays_green_while_the_rule_rolls_out(self) -> None:
        self.repo.clean()
        self.repo.write(".claude/settings.json", "{}\n")
        self.assertEqual(run_cli(self.repo.root, "--profile", "baseline")[0], 0)

    def test_rule_can_be_promoted_on_the_command_line(self) -> None:
        self.repo.clean()
        self.repo.write(".claude/settings.json", "{}\n")
        code, _ = run_cli(self.repo.root, "--profile", "baseline", "--rule", "R011")
        self.assertEqual(code, 1)


# The tag-anchored shape every repository converged on. The comment is kept
# verbatim on purpose: every fix left it behind, so a rule that cannot tell a
# comment from a live assertion reports all four of them.
TAG_ANCHORED_RELEASE = """name: Release

on:
  push:
    branches: [main]

jobs:
  artifacts:
    runs-on: ubuntu-latest
    steps:
      - name: Verify exact release identity
        env:
          RELEASE_SHA: ${{ needs.version.outputs.sha }}
          RELEASE_TAG: ${{ needs.version.outputs.tag_name }}
        run: |
          set -euo pipefail
          # Anchor on the commit the release TAG resolves to, never on
          # github.sha. Asserting RELEASE_SHA == GITHUB_SHA made the publish job
          # fail, and the next push skipped it (created != true).
          tag_commit="$(git rev-list -n 1 \"$RELEASE_TAG\")"
          test \"$tag_commit\" = \"$RELEASE_SHA\"
          test \"$(git rev-parse HEAD)\" = \"$RELEASE_SHA\"
"""


class TestR013ScopeCaller(ContractTestCase):
    """R013 only checks explicit literal scope callers, not arbitrary workflows."""

    def setUp(self) -> None:
        super().setUp()
        self.repo.clean()
        from plan_ci_scope import load_policy, caller_snippet

        self.policy = load_policy()
        self.snippet = caller_snippet
        self.sha = "a" * 40
        self.workflow = self.policy["caller"]["workflow"]

    def write(self, body: str) -> None:
        self.repo.write(".github/workflows/ci.yml", "name: CI\njobs:\n" + body)

    def check(self, *args: str):
        code, findings = run_cli(self.repo.root, "--profile", "strict", *args)
        return code, [entry for entry in findings if entry["rule_id"] == "R013"]

    def test_generated_cross_platform_and_windows_host_caller(self) -> None:
        for profile in self.policy["profiles"]:
            for force in (False, True):
                with self.subTest(profile=profile, force=force):
                    caller = self.snippet(self.policy, self.sha, profile, force)
                    self.assertIn(f"uses: {self.workflow}@{self.sha}", caller)
                    self.assertIn(f"policy-ref: {self.sha}", caller)
                    self.write(caller)
                    self.assertEqual(self.check("--error-rule", "R013"), (0, []))

    def test_wrong_ref_profile_and_full_scope_are_drift(self) -> None:
        caller = self.snippet(self.policy, self.sha, "cross-platform-native")
        for bad, reason in (
            (caller.replace(f"@{self.sha}", "@main"), "full reviewed"),
            (caller.replace(f"policy-ref: {self.sha}", "policy-ref: " + "b" * 40), "match"),
            (caller.replace("cross-platform-native", "unsupported"), "profile"),
            (caller.replace(self.policy["caller"]["force_full_values"]["non_pr"], "false"), "force-full"),
            (caller.replace(f"      policy-ref: {self.sha}\n", ""), "policy-ref"),
            (caller.replace("      force-full:", "      ignored:"), "force-full"),
        ):
            with self.subTest(reason=reason):
                self.write(bad)
                code, findings = self.check()
                self.assertEqual(code, 0)
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0]["severity"], "warning")
                self.assertIn(reason, findings[0]["message"])
                code, findings = self.check("--error-rule", "R013")
                self.assertEqual(code, 1)
                self.assertEqual(findings[0]["severity"], "error")

    def test_no_opt_in_even_with_comments_and_shell_examples(self) -> None:
        self.write(
            f"  test:\n    # uses: {self.workflow}@main\n"
            "    runs-on: ubuntu-latest\n    steps:\n"
            "      - run: |\n"
            f"          uses: {self.workflow}@main\n"
            "          with:\n            policy-ref: main\n"
        )
        self.assertEqual(self.check("--error-rule", "R013"), (0, []))

    def test_multiline_and_ambiguous_caller_is_not_accepted(self) -> None:
        caller = self.snippet(self.policy, self.sha, "windows-host")
        for bad in (
            caller.replace(f"uses: {self.workflow}@", f"uses: >-\n      {self.workflow}@"),
            caller.replace("    with:", "    with: {}"),
            caller.replace("  scope:", "  scope: &alias"),
            caller.replace(f"policy-ref: {self.sha}", f"policy-ref: >-\n        {self.sha}"),
            caller.replace("      profile: windows-host", "      profile: windows-host\n      profile: cross-platform-native"),
            caller.replace("      force-full: " + self.policy["caller"]["force_full_values"]["non_pr"], "      force-full: 'true'"),
        ):
            with self.subTest(bad=bad):
                self.write(bad)
                code, findings = self.check("--error-rule", "R013")
                self.assertEqual(code, 1)
                self.assertEqual(len(findings), 1)

    def test_other_job_cannot_supply_missing_inputs(self) -> None:
        self.write(
            f"  scope:\n    uses: {self.workflow}@{self.sha}\n"
            "  elsewhere:\n    uses: example/example/.github/workflows/ci.yml@v1\n"
            f"    with:\n      policy-ref: {self.sha}\n"
            "      profile: windows-host\n      force-full: true\n"
        )
        code, findings = self.check("--error-rule", "R013")
        self.assertEqual(code, 1)
        self.assertEqual(len(findings), 1)
        self.assertIn("job scope:", findings[0]["message"])

    def test_quoted_literals_and_indentation(self) -> None:
        caller = self.snippet(self.policy, self.sha, "windows-host")
        caller = caller.replace(f"{self.workflow}@{self.sha}", f'"{self.workflow}@{self.sha}"')
        caller = caller.replace(f"policy-ref: {self.sha}", f"policy-ref: '{self.sha}' # reviewed")
        caller = "\n".join("  " + line for line in caller.splitlines()) + "\n"
        self.write(caller)
        self.assertEqual(self.check("--error-rule", "R013"), (0, []))


class TestR012ReleaseIdentity(ContractTestCase):
    """R012 — release identity resolves the tag, never github.sha."""

    def write_release(self, body: str, name: str = "release.yml") -> None:
        self.repo.clean()
        self.repo.write(f".github/workflows/{name}", body)

    def r012(self, *args: str) -> list[dict]:
        _, findings = run_cli(self.repo.root, "--profile", "strict", *args)
        return [item for item in findings if item["rule_id"] == "R012"]

    def test_tag_anchored_workflow_is_clean(self) -> None:
        self.write_release(TAG_ANCHORED_RELEASE)
        self.assertEqual(self.r012(), [])

    def test_shell_comparison_against_github_sha_is_reported(self) -> None:
        self.write_release(
            TAG_ANCHORED_RELEASE.replace(
                '          test \"$(git rev-parse HEAD)\" = \"$RELEASE_SHA\"\n',
                '          test \"$RELEASE_SHA\" = \"$GITHUB_SHA\"\n',
            )
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertTrue(findings[0]["path"].startswith(".github/workflows/release.yml:"))
        self.assertIn("$RELEASE_SHA", findings[0]["message"])

    def test_double_bracket_comparison_is_reported(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          if [[ \"$RELEASE_SHA\" != \"$GITHUB_SHA\" ]]; then\n'
            '            exit 1\n'
            "          fi\n"
        )
        self.assertEqual(len(self.r012()), 1)

    def test_a_comment_explaining_the_old_assertion_is_not_reported(self) -> None:
        # The comment in TAG_ANCHORED_RELEASE names both variables; stripped, it
        # must produce nothing.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            "          # Asserting RELEASE_SHA == GITHUB_SHA made the publish job fail.\n"
            "          # github.sha is never a safe anchor.\n"
            '          test \"$tag_commit\" = \"$RELEASE_SHA\"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_inline_comment_is_stripped_before_matching(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test \"$tag_commit\" = \"$RELEASE_SHA\"  # was RELEASE_SHA == GITHUB_SHA\n'
        )
        self.assertEqual(self.r012(), [])

    def test_binding_consumed_by_a_comparison_is_reported(self) -> None:
        # The shape dcc-mcp-aftereffects shipped before PIP-4497.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  attach:\n"
            "    steps:\n"
            "      - name: Attach release artifacts\n"
            "        env:\n"
            "          EXPECTED_SHA: ${{ github.sha }}\n"
            "        run: |\n"
            '          test \"$(git rev-parse HEAD)\" = \"$EXPECTED_SHA\"\n'
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("EXPECTED_SHA", findings[0]["message"])

    def test_provenance_binding_is_not_reported(self) -> None:
        # dcc-mcp-tiled binds EXPECTED_SHA to the run head only to record
        # artefact provenance; nothing compares it.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  recapture:\n"
            "    steps:\n"
            "      - name: Recapture artifact identity\n"
            "        env:\n"
            "          EXPECTED_SHA: ${{ github.sha }}\n"
            "        run: >-\n"
            '          python tools/verify_workflow_artifact.py --head-sha \"${EXPECTED_SHA}\"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_a_binding_is_scoped_to_its_own_step(self) -> None:
        # The regression that produced seven false positives on dcc-mcp-tiled: a
        # step that binds EXPECTED_SHA to the *tag* and compares it, followed by
        # an unrelated step that binds the same name to github.sha.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - name: Verify release identity\n"
            "        env:\n"
            "          EXPECTED_SHA: ${{ steps.target.outputs.tag_sha }}\n"
            "        run: |\n"
            '          if [[ \"$(git rev-parse HEAD)\" != \"$EXPECTED_SHA\" ]]; then\n'
            "            exit 1\n"
            "          fi\n"
            "      - name: Recapture artifact identity\n"
            "        env:\n"
            "          EXPECTED_SHA: ${{ github.sha }}\n"
            "        run: >-\n"
            '          python tools/verify_workflow_artifact.py --head-sha \"${EXPECTED_SHA}\"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_a_non_identity_comparison_is_not_reported(self) -> None:
        # dcc-mcp-core compares latest_main to the run head on purpose.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          if [ \"$latest_main\" != \"$GITHUB_SHA\" ]; then\n'
            "            exit 1\n"
            "          fi\n"
        )
        self.assertEqual(self.r012(), [])

    def test_release_tag_version_comparison_is_not_reported(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          if [ \"$RELEASE_TAG\" != \"v$RELEASE_VERSION\" ]; then\n'
            "            exit 1\n"
            "          fi\n"
        )
        self.assertEqual(self.r012(), [])

    def test_git_show_and_checkout_refs_are_not_reported(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - uses: actions/checkout@v6\n"
            "        with:\n"
            "          ref: ${{ github.sha }}\n"
            "      - run: |\n"
            '          git show \"${GITHUB_SHA}:tools/check_release_assets.py\"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_every_offending_line_is_reported(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          if [ \"$remote_tag_sha\" != \"$GITHUB_SHA\" ]; then\n'
            "            exit 1\n"
            "          fi\n"
            '          if [ \"$release_target\" != \"$GITHUB_SHA\" ]; then\n'
            "            exit 1\n"
            "          fi\n"
        )
        self.assertEqual(len(self.r012()), 2)

    def test_workflows_outside_the_release_globs_are_untouched(self) -> None:
        self.repo.clean()
        self.repo.write(
            ".github/workflows/ci.yml",
            "name: CI\njobs:\n  build:\n    steps:\n"
            "      - run: |\n"
            '          test \"$RELEASE_SHA\" = \"$GITHUB_SHA\"\n',
        )
        self.assertEqual(self.r012(), [])

    def test_severity_is_a_warning(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test \"$RELEASE_SHA\" = \"$GITHUB_SHA\"\n'
        )
        self.assertEqual({item["severity"] for item in self.r012()}, {"warning"})
        self.assertEqual(run_cli(self.repo.root, "--profile", "strict")[0], 0)

    def test_baseline_profile_stays_green_while_the_rule_rolls_out(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test \"$RELEASE_SHA\" = \"$GITHUB_SHA\"\n'
        )
        self.assertEqual(run_cli(self.repo.root, "--profile", "baseline")[0], 0)

    # --- Defect regressions fixed alongside the original R012 rollout ---

    def test_camelcase_identity_shell_comparison_is_reported(self) -> None:
        # F1 — release-please's `targetCommitish` is a release identity even
        # without underscores; matching must not depend on snake_case spelling.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test \"$targetCommitish\" = \"$GITHUB_SHA\"\n'
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("targetCommitish", findings[0]["message"])

    def test_underscore_identity_still_works_beside_camelcase(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test \"$TARGET_COMMITISH\" = \"$GITHUB_SHA\"\n'
        )
        self.assertEqual(len(self.r012()), 1)

    def test_camelcase_identity_binding_to_run_head_is_reported(self) -> None:
        # F1 also applies to YAML identity bindings, not only shell comparisons.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  attach:\n"
            "    steps:\n"
            "      - name: Attach release artifacts\n"
            "        env:\n"
            "          targetCommitish: ${{ github.sha }}\n"
            "        run: |\n"
            '          test \"$targetCommitish\" = \"$tag_commit\"\n'
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("targetCommitish", findings[0]["message"])

    def test_standalone_env_expression_comparison_is_reported(self) -> None:
        # F2 — a `${{ ... }}` comparison in `if:` must clear both the run-head
        # and identity gates; previously the wrapper was stripped from the span.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - if: ${{ env.RELEASE_SHA != github.sha }}\n"
            "        run: exit 1\n"
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("RELEASE_SHA", findings[0]["message"])

    def test_standalone_steps_output_expression_is_reported(self) -> None:
        # F2 — a `steps.<id>.outputs.<name>` operand is matched on its tail.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - id: resolve\n"
            "        run: echo sha=abc\n"
            "      - if: ${{ steps.resolve.outputs.release_sha != github.sha }}\n"
            "        run: exit 1\n"
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("release_sha", findings[0]["message"])

    def test_standalone_needs_output_expression_is_reported(self) -> None:
        # F2 — the same for a `needs.<job>.outputs.<name>` operand.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  version:\n"
            "    runs-on: ubuntu-latest\n"
            "    outputs:\n"
            "      release_sha: ${{ steps.v.outputs.sha }}\n"
            "    steps:\n"
            "      - id: v\n"
            "        run: echo sha=abc\n"
            "  publish:\n"
            "    needs: version\n"
            "    steps:\n"
            "      - if: ${{ needs.version.outputs.release_sha != github.sha }}\n"
            "        run: exit 1\n"
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("release_sha", findings[0]["message"])

    def test_embedded_expression_shell_comparison_is_reported(self) -> None:
        # X2 — both operands interpolated with `${{ ... }}` inside `[ ]`.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          if [ \"${{ env.RELEASE_SHA }}\" != \"${{ github.sha }}\" ]; then\n'
            "            exit 1\n"
            "          fi\n"
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("RELEASE_SHA", findings[0]["message"])

    def test_embedded_expression_double_bracket_comparison_is_reported(self) -> None:
        # X2 — the same shape inside `[[ ]]`, matched on the outputs tail.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          if [[ \"${{ needs.release.outputs.tag_sha }}\" != \"${{ github.sha }}\" ]]; then\n'
            "            exit 1\n"
            "          fi\n"
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("tag_sha", findings[0]["message"])

    def test_expression_binding_consumed_by_a_comparison_is_reported(self) -> None:
        # The binding is consumed through `${{ env.NAME }}`; the comparison
        # itself carries no run head, so only the binding loop can report it.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  attach:\n"
            "    steps:\n"
            "      - name: Attach\n"
            "        env:\n"
            "          EXPECTED_SHA: ${{ github.sha }}\n"
            "        run: |\n"
            '          if [ \"${{ env.EXPECTED_SHA }}\" != \"$tag_commit\" ]; then\n'
            "            exit 1\n"
            "          fi\n"
        )
        findings = self.r012()
        self.assertEqual(len(findings), 1)
        self.assertIn("EXPECTED_SHA", findings[0]["message"])

    def test_if_guarded_test_command_is_still_a_comparison(self) -> None:
        # Real `test` command behind `if` remains reported after tightening the
        # command-position boundary.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          if test \"$RELEASE_SHA\" = \"$GITHUB_SHA\"; then\n'
            "            exit 1\n"
            "          fi\n"
        )
        self.assertEqual(len(self.r012()), 1)

    def test_quoted_echo_smoke_test_is_not_reported(self) -> None:
        # X1 — `test` inside an echoed string is an argument, not a command.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          echo \"smoke test: RELEASE_SHA=$RELEASE_SHA GITHUB_SHA=$GITHUB_SHA passed\"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_make_test_assignment_arguments_are_not_reported(self) -> None:
        # X1 — `make test NAME=...` arguments are not a shell `test` command,
        # even though the line names both a release identity and the run head.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            "          make test RELEASE_SHA=$RELEASE_SHA GITHUB_SHA=$GITHUB_SHA\n"
        )
        self.assertEqual(self.r012(), [])

    def test_provenance_expression_echo_is_not_reported(self) -> None:
        # A run-head sha recorded in an echo, with no comparison, stays clean.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          echo \"built from ${{ github.sha }}\"\n'
            '          echo \"release sha ${{ env.RELEASE_SHA }}\"\n'
        )
        self.assertEqual(self.r012(), [])

    # --- Quote/boundary false positives fixed after the d334 source rollout ---

    def test_quoted_bracket_provenance_echo_is_not_reported(self) -> None:
        # A bracket inside a quoted echo string records provenance, it is not a
        # shell comparison, so it must not open an identity span.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          echo "[ $RELEASE_SHA != $GITHUB_SHA ]"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_test_file_check_then_echo_is_not_reported(self) -> None:
        # `test -f artifact` asserts no identity; its span must stop at the `;`
        # command boundary instead of absorbing the following `echo`.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test -f artifact; echo "RELEASE_SHA=$RELEASE_SHA GITHUB_SHA=$GITHUB_SHA"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_test_file_check_and_echo_is_not_reported(self) -> None:
        # The same boundary rule across an `&&` list.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test -f artifact && echo "RELEASE_SHA=$RELEASE_SHA GITHUB_SHA=$GITHUB_SHA"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_test_file_check_or_echo_is_not_reported(self) -> None:
        # The same boundary rule across an `||` list.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test -f artifact || echo "RELEASE_SHA=$RELEASE_SHA GITHUB_SHA=$GITHUB_SHA"\n'
        )
        self.assertEqual(self.r012(), [])

    def test_dotted_string_literal_is_not_a_context_operand(self) -> None:
        # `'env.RELEASE_SHA'` is a quoted string literal inside the expression,
        # not a context operand, so it is never matched as a release identity.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - if: ${{ github.sha != 'env.RELEASE_SHA' }}\n"
            "        run: exit 1\n"
        )
        self.assertEqual(self.r012(), [])

    def test_reversed_dotted_string_literal_is_not_a_context_operand(self) -> None:
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - if: ${{ 'env.RELEASE_SHA' != github.sha }}\n"
            "        run: exit 1\n"
        )
        self.assertEqual(self.r012(), [])

    # --- guards: the boundary/literal fixes must not weaken real detections ---

    def test_unquoted_bracket_comparison_is_still_reported(self) -> None:
        # A real `[ ]` comparison at command position stays reported even though
        # quoted brackets are now ignored.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          if [ $RELEASE_SHA != $GITHUB_SHA ]; then\n'
            "            exit 1\n"
            "          fi\n"
        )
        self.assertEqual(len(self.r012()), 1)

    def test_reversed_standalone_expression_is_still_reported(self) -> None:
        # The dotted operand still matches when it is the right-hand operand.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - if: ${{ github.sha != env.RELEASE_SHA }}\n"
            "        run: exit 1\n"
        )
        self.assertEqual(len(self.r012()), 1)

    def test_real_test_comparison_before_separator_is_still_reported(self) -> None:
        # Truncating a `test` span at a command boundary keeps a genuine
        # comparison that precedes the separator.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - run: |\n"
            '          test "$RELEASE_SHA" = "$GITHUB_SHA" && echo matched\n'
        )
        self.assertEqual(len(self.r012()), 1)

    def test_real_operand_survives_beside_string_literal(self) -> None:
        # Masking quoted literals must not hide a real dotted operand that sits
        # beside a string literal in the same `${{ ... }}` expression.
        self.write_release(
            "name: Release\n"
            "jobs:\n"
            "  publish:\n"
            "    steps:\n"
            "      - if: ${{ env.RELEASE_SHA != github.sha && github.ref != 'refs/heads/env.RELEASE_SHA' }}\n"
            "        run: exit 1\n"
        )
        self.assertEqual(len(self.r012()), 1)


    def test_unquoted_brackets_and_keywords_in_arguments_are_not_commands(self) -> None:
        for command in (
            'echo [ "$RELEASE_SHA" != "$GITHUB_SHA" ]',
            'printf "%s\\n" [ "$RELEASE_SHA" != "$GITHUB_SHA" ]',
            'echo [[ "$RELEASE_SHA" != "$GITHUB_SHA" ]]',
            'echo if test "$RELEASE_SHA" = "$GITHUB_SHA"',
            'echo then [ "$RELEASE_SHA" = "$GITHUB_SHA" ]',
        ):
            with self.subTest(command=command):
                self.write_release('jobs:\n  release:\n    steps:\n      - run: |\n          ' + command + '\n')
                self.assertEqual(self.r012(), [])

    def test_single_quoted_and_escaped_shell_tokens_are_literals(self) -> None:
        for command in (
            'test \'$RELEASE_SHA\' = "$GITHUB_SHA"',
            'test "$RELEASE_SHA" = \'$GITHUB_SHA\'',
            '[ \'${RELEASE_SHA}\' != "$GITHUB_SHA" ]',
            'test "\\$RELEASE_SHA" = "$GITHUB_SHA"',
            'test "$RELEASE_SHA" = "\\$GITHUB_SHA"',
            'test \\$RELEASE_SHA = "$GITHUB_SHA"',
        ):
            with self.subTest(command=command):
                self.write_release('jobs:\n  release:\n    steps:\n      - run: |\n          ' + command + '\n')
                self.assertEqual(self.r012(), [])

    def test_real_commands_and_double_quoted_expansions_remain_reported(self) -> None:
        for command in (
            'if [ "$RELEASE_SHA" != "$GITHUB_SHA" ]; then exit 1; fi',
            '{ [[ "$RELEASE_SHA" != "$GITHUB_SHA" ]]; }',
            '! [ "$RELEASE_SHA" = "$GITHUB_SHA" ]',
            'builtin test "$RELEASE_SHA" = "$GITHUB_SHA"',
            'command test "$RELEASE_SHA" = "$GITHUB_SHA"',
            'true && test "$RELEASE_SHA" = "$GITHUB_SHA"',
            'test "\'$RELEASE_SHA\'" = "$GITHUB_SHA"',
        ):
            with self.subTest(command=command):
                self.write_release('jobs:\n  release:\n    steps:\n      - run: |\n          ' + command + '\n')
                self.assertEqual(len(self.r012()), 1)

    def test_github_interpolation_survives_shell_single_quotes(self) -> None:
        self.write_release("jobs:\n  release:\n    steps:\n      - run: |\n          test '${{ env.RELEASE_SHA }}' = '${{ github.sha }}'\n")
        self.assertEqual(len(self.r012()), 1)

    def test_quoted_github_expression_operand_is_not_run_head(self) -> None:
        self.write_release("jobs:\n  release:\n    steps:\n      - if: ${{ env.RELEASE_SHA != 'github.sha' }}\n        run: exit 1\n")
        self.assertEqual(self.r012(), [])

    def test_bound_identity_consumed_only_as_shell_literal_is_clean(self) -> None:
        self.write_release("jobs:\n  release:\n    steps:\n      - env:\n          EXPECTED_SHA: ${{ github.sha }}\n        run: |\n          test '$EXPECTED_SHA' = \"$tag_commit\"\n")
        self.assertEqual(self.r012(), [])


class TestAnnotationOutput(ContractTestCase):
    def test_github_format_marks_the_file_and_rule(self) -> None:
        self.repo.clean()
        self.repo.write("coverage.json", "{}")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            main(["--root", str(self.repo.root), "--contract", CONTRACT, "--format", "github"])
        output = stderr.getvalue()
        self.assertIn("::error file=coverage.json,title=Repo contract R001::", output)
        self.assertIn("R001 no-root-artifacts", output)

    def test_text_format_is_human_readable(self) -> None:
        self.repo.clean()
        self.repo.write("coverage.json", "{}")
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            main(["--root", str(self.repo.root), "--contract", CONTRACT, "--format", "text"])
        self.assertIn("[ERROR  ] R001 no-root-artifacts (coverage.json)", stdout.getvalue())

    def test_findings_are_sorted_errors_first(self) -> None:
        self.repo.clean()
        self.repo.write("coverage.json", "{}")
        self.repo.write("scratch-notes.md", "x\n")
        _, findings = run_cli(self.repo.root, "--profile", "strict")
        severities = [item["severity"] for item in findings]
        self.assertEqual(severities, sorted(severities, key=lambda s: s != "error"))


class AdapterContractTestCase(ContractTestCase):
    """Shared fixtures for the A0xx adapter contract."""

    def adapter_clean(self, **ruff: str) -> None:
        """A minimal Python adapter package that satisfies the strict profile."""
        self.repo.clean()
        body = "".join(f"{key} = {value}\n" for key, value in ruff.items())
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.9"\n'
            'dependencies = ["dcc-mcp-core>=0.20.40,<1.0.0"]\n'
            "\n[tool.ruff]\n"
            f"line-length = {ruff.get('line-length', 120)}\n"
            f"{body}",
        )
        self.repo.write("src/dcc_mcp_demo/__init__.py", "")
        self.repo.write(".pre-commit-config.yaml", "repos: []\n")

    def findings_for(self, rule_id: str, findings: list[dict]) -> list[dict]:
        return [item for item in findings if item["rule_id"] == rule_id]


class TestA001DeprecatedAlias(AdapterContractTestCase):
    def test_clean_adapter_passes_baseline(self) -> None:
        self.adapter_clean()
        code, findings = run_cli(
            self.repo.root, "--profile", "baseline", contract=ADAPTER_CONTRACT
        )
        self.assertEqual(code, 0, findings)

    def test_import_from_the_provider_is_an_error(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            "from dcc_mcp_core.deployment import INSTALL_SOP_SCHEMA_VERSION\n",
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 1)
        self.assertEqual(self.severities(findings, "A001"), {"error"})
        self.assertEqual(findings[0]["path"], "src/dcc_mcp_demo/install.py")

    def test_guarded_import_and_its_fallback_are_both_reported(self) -> None:
        """The fallback exists only to support the import; both must go."""
        self.adapter_clean()
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            "try:\n"
            "    from dcc_mcp_core.deployment import (\n"
            "        INSTALL_EXIT_OK,\n"
            "        INSTALL_SOP_SCHEMA_VERSION,\n"
            "    )\n"
            "except ImportError:\n"
            "    INSTALL_EXIT_OK = 0\n"
            "    INSTALL_SOP_SCHEMA_VERSION = 1\n",
        )
        _, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        hits = self.findings_for("A001", findings)
        self.assertEqual(len(hits), 1)
        self.assertIn("L2", hits[0]["message"])
        self.assertIn("L8", hits[0]["message"])

    def test_module_qualified_attribute_access_is_reported(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            "import dcc_mcp_core.deployment as deployment\n"
            "REVISION = deployment.INSTALL_SOP_SCHEMA_VERSION\n",
        )
        _, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(len(self.findings_for("A001", findings)), 1)

    def test_a_mention_in_a_comment_or_docstring_is_not_a_reference(self) -> None:
        """The six adapters that document *why* the alias is wrong are clean."""
        self.adapter_clean()
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            '"""Core exports ``INSTALL_SOP_SCHEMA_VERSION``; never use it."""\n'
            "# INSTALL_SOP_SCHEMA_VERSION is the artifact revision, not the report field.\n"
            'NAME = "INSTALL_SOP_SCHEMA_VERSION"\n',
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)
        self.assertEqual(self.findings_for("A001", findings), [])

    def test_a_similar_but_different_name_is_not_reported(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            "from dcc_mcp_core.deployment import _DEPRECATED_INSTALL_SOP_SCHEMA_VERSION\n"
            "from dcc_mcp_core.deployment import INSTALL_SOP_SCHEMA_REVISION\n",
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)

    def test_test_directories_are_out_of_scope(self) -> None:
        """The guard tests must be able to name the alias they guard against."""
        self.adapter_clean()
        self.repo.write(
            "tests/test_install_lifecycle.py",
            "def test_alias_is_ignored(monkeypatch):\n"
            '    monkeypatch.setattr(install, "INSTALL_SOP_SCHEMA_VERSION", 2)\n',
        )
        self.repo.write(
            "src/dcc_mcp_demo/tests/test_helpers.py",
            "from dcc_mcp_core.deployment import INSTALL_SOP_SCHEMA_VERSION\n",
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)
        self.assertEqual(self.findings_for("A001", findings), [])

    def test_the_provider_may_define_and_export_the_alias(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "python/dcc_mcp_core/deployment/install_sop.py",
            "INSTALL_SOP_SCHEMA_VERSION = 2\n"
            "from dcc_mcp_core.deployment.install_sop import INSTALL_SOP_SCHEMA_VERSION\n",
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)

    def test_an_unparseable_file_is_reported_as_a_blind_spot(self) -> None:
        self.adapter_clean()
        self.repo.write("src/dcc_mcp_demo/broken.py", "def oops(:\n")
        _, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        notices = [item for item in findings if item["severity"] == "notice"]
        self.assertEqual(len(notices), 1)
        self.assertIn("broken.py", notices[0]["path"])


class TestA002HandRolledSchemaVersion(AdapterContractTestCase):
    def test_hard_coded_report_schema_version_warns(self) -> None:
        self.adapter_clean()
        self.repo.write("src/dcc_mcp_demo/install.py", "FALLBACK_REPORT_SCHEMA_VERSION = 1\n")
        code, findings = run_cli(
            self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT
        )
        self.assertEqual(code, 0)
        hits = self.findings_for("A002", findings)
        self.assertEqual(len(hits), 1)
        self.assertIn("FALLBACK_REPORT_SCHEMA_VERSION = 1", hits[0]["message"])

    def test_an_unrelated_schema_constant_is_not_reported(self) -> None:
        self.adapter_clean()
        self.repo.write("src/dcc_mcp_demo/receipt.py", "RECEIPT_SCHEMA_VERSION = 3\n")
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A002", findings), [])

    def test_a_non_integer_value_is_not_a_hard_coded_version(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            'FALLBACK_REPORT_SCHEMA_VERSION = "1"\nFALLBACK_REPORT_SCHEMA_VERSION_2 = True\n',
        )
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A002", findings), [])

    def test_a_schema_version_read_from_core_is_not_reported(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            "from dcc_mcp_core.deployment import install_sop_report_schema_version\n"
            "REPORT_SCHEMA_VERSION = install_sop_report_schema_version()\n",
        )
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A002", findings), [])


class TestA003CoreFloor(AdapterContractTestCase):
    def test_a_declared_lower_bound_passes(self) -> None:
        self.adapter_clean()
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)

    def test_an_unversioned_core_dependency_is_an_error(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.9"\n'
            "dependencies = [\n"
            '    "dcc-mcp-core",\n'
            '    "pydantic>=2",\n'
            "]\n",
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 1)
        self.assertEqual(self.severities(findings, "A003"), {"error"})

    def test_a_multiline_dependency_array_is_read(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            "dependencies = [\n"
            '    "dcc-mcp-core>=0.20.36",   # same batch as dcc-mcp-server\n'
            '    "pydantic>=2",\n'
            "]\n",
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)

    def test_a_comment_on_the_opening_line_does_not_hide_the_array(self) -> None:
        """`dependencies = [  # note` must still parse as an array, not as `[`."""
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.9"\n'
            "dependencies = [  # Core floor\n"
            '    "dcc-mcp-core",\n'
            '    "pydantic>=2",\n'
            "]\n",
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 1)
        self.assertEqual(self.severities(findings, "A003"), {"error"})

    def test_a_poetry_dependency_table_is_read(self) -> None:
        """`[tool.poetry.dependencies]` is a table, so the floor lives in the value."""
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[tool.poetry]\n"
            'name = "dcc-mcp-demo"\n'
            "\n[tool.poetry.dependencies]\n"
            'python = "^3.10"\n'
            'dcc-mcp-core = "*"\n',
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 1)
        hits = self.findings_for("A003", findings)
        self.assertEqual(len(hits), 1)
        self.assertIn("tool.poetry.dependencies", hits[0]["message"])

    def test_a_poetry_dependency_with_a_lower_bound_passes(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[tool.poetry]\n"
            'name = "dcc-mcp-demo"\n'
            "\n[tool.poetry.dependencies]\n"
            'python = "^3.10"\n'
            'dcc-mcp-core = ">=0.20.40"\n',
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)

    def test_a_poetry_declared_constraint_list_is_read(self) -> None:
        """Poetry allows `dcc-mcp-core = [">=0.20.40", "<1.0.0"]`."""
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[tool.poetry]\n"
            'name = "dcc-mcp-demo"\n'
            "\n[tool.poetry.dependencies]\n"
            'dcc-mcp-core = [">=0.20.40", "<1.0.0"]\n',
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)

    def test_a_repository_without_core_is_out_of_scope(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.9"\n'
            'dependencies = ["pydantic>=2"]\n',
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)

    def test_a_self_reference_in_an_extra_is_out_of_scope(self) -> None:
        """`dcc-mcp-core[test]` in a dev extra is not a deployment requirement."""
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-core"\n'
            'requires-python = ">=3.7"\n'
            'dependencies = ["dcc-mcp-server>=0.18.17,<1.0.0"]\n'
            "\n[project.optional-dependencies]\n"
            'dev = ["dcc-mcp-core[test]"]\n',
        )
        code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0, findings)


class TestA012CoreFloorBaseline(AdapterContractTestCase):
    """A012 — the declared floor is high enough, not merely declared.

    A003 already fails an unversioned Core dependency, so this rule stays silent
    there: one gap, one finding.
    """

    def strict(self) -> tuple[int, list[dict]]:
        return run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)

    def a012(self, findings: list[dict]) -> list[dict]:
        return self.findings_for("A012", findings)

    def core(self, requirements: str, table: str = "[project]") -> None:
        header = table if table == "[project]" else table
        body = (
            f'name = "dcc-mcp-demo"\ndependencies = [\n{requirements}\n]\n'
            if header == "[project]"
            else f'name = "dcc-mcp-demo"\n{requirements}\n'
        )
        self.repo.write("pyproject.toml", f"{header}\n{body}")

    def test_a_floor_at_the_target_passes(self) -> None:
        self.adapter_clean()
        _code, findings = self.strict()
        self.assertEqual(self.a012(findings), [])

    def test_a_floor_at_the_baseline_is_a_notice(self) -> None:
        self.adapter_clean()
        self.core('    "dcc-mcp-core>=0.20.36,<1.0.0",')
        code, findings = self.strict()
        self.assertEqual(self.severities(findings, "A012"), {"notice"})
        self.assertEqual(code, 0, "a notice must never fail the build")

    def test_a_floor_below_the_baseline_warns(self) -> None:
        self.adapter_clean()
        self.core('    "dcc-mcp-core>=0.18.2,<1.0.0",')
        _code, findings = self.strict()
        self.assertEqual(self.severities(findings, "A012"), {"warning"})
        self.assertIn("0.20.36", self.a012(findings)[0]["message"])

    def test_an_upper_bound_is_not_mistaken_for_a_floor(self) -> None:
        # `,<1.0.0` must not be read as a 1.0.0 floor and mask the real one.
        self.adapter_clean()
        self.core('    "dcc-mcp-core>=0.19.0,<1.0.0",')
        _code, findings = self.strict()
        self.assertEqual(self.severities(findings, "A012"), {"warning"})

    def test_the_highest_declared_bound_wins(self) -> None:
        self.adapter_clean()
        self.core('    "dcc-mcp-core>=0.18.2",\n    "dcc-mcp-core>=0.20.36",')
        _code, findings = self.strict()
        self.assertEqual(self.severities(findings, "A012"), {"notice"})

    def test_a_caret_operator_is_a_floor(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[tool.poetry.dependencies]\n"
            'name = "dcc-mcp-demo"\n'
            'dcc-mcp-core = "^0.18.2"\n',
        )
        _code, findings = self.strict()
        self.assertEqual(self.severities(findings, "A012"), {"warning"})

    def test_poetry_multi_constraint_uses_the_highest(self) -> None:
        self.repo.write(
            "pyproject.toml",
            "[tool.poetry.dependencies]\n"
            'name = "dcc-mcp-demo"\n'
            'dcc-mcp-core = [">=0.18.2", "<1.0.0"]\n',
        )
        _code, findings = self.strict()
        self.assertEqual(self.severities(findings, "A012"), {"warning"})

    def test_an_unversioned_dependency_is_left_to_a003(self) -> None:
        self.adapter_clean()
        self.core('    "dcc-mcp-core",')
        _code, findings = self.strict()
        self.assertEqual(self.a012(findings), [])
        self.assertEqual(self.severities(findings, "A003"), {"error"})

    def test_a_repository_without_core_is_out_of_scope(self) -> None:
        self.adapter_clean()
        self.core('    "pydantic>=2",')
        _code, findings = self.strict()
        self.assertEqual(self.a012(findings), [])

    def test_the_rule_is_not_in_the_baseline_profile(self) -> None:
        self.adapter_clean()
        self.core('    "dcc-mcp-core>=0.18.2,<1.0.0",')
        _code, findings = run_cli(self.repo.root, contract=ADAPTER_CONTRACT)
        self.assertEqual(self.a012(findings), [])


class TestA004LineLength(AdapterContractTestCase):
    def test_the_baseline_value_passes(self) -> None:
        self.adapter_clean()
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A004", findings), [])

    def test_a_divergent_value_warns(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.9"\n'
            'dependencies = ["dcc-mcp-core>=0.20.40"]\n'
            "\n[tool.ruff]\n"
            "line-length = 100\n",
        )
        code, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0)
        hits = self.findings_for("A004", findings)
        self.assertEqual(len(hits), 1)
        self.assertIn("line-length = 100", hits[0]["message"])
        self.assertIn("120", hits[0]["message"])

    def test_a_ruff_table_that_omits_line_length_is_reported(self) -> None:
        # The table is there but silent on line-length, so ruff falls back to
        # its own default of 88. That silence is the drift the rule exists for.
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.9"\n'
            'dependencies = ["dcc-mcp-core>=0.20.40"]\n'
            "\n[tool.ruff]\n"
            'target-version = "py39"\n',
        )
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        hits = self.findings_for("A004", findings)
        self.assertEqual(len(hits), 1)
        self.assertIn("declares no line-length", hits[0]["message"])
        # The gap is not reported twice: A021 sees a ruff configuration.
        self.assertEqual(self.findings_for("A021", findings), [])

    def test_a_repository_with_no_ruff_table_is_left_to_a021(self) -> None:
        # Used to be reported here as "declares no line-length". The setting
        # cannot be wrong when it is nowhere, and A021 already reports it.
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.9"\n'
            'dependencies = ["dcc-mcp-core>=0.20.40"]\n',
        )
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A004", findings), [])
        self.assertEqual(len(self.findings_for("A021", findings)), 1)

    def test_a_repository_without_pyproject_is_left_to_a005(self) -> None:
        self.repo.clean()
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A004", findings), [])

    def test_a_standalone_ruff_toml_is_read_first(self) -> None:
        # ruff resolves a standalone ruff.toml before pyproject.toml, so the
        # gate has to as well -- otherwise a repository that moves its config
        # is reported as "declares no line-length" when the value is simply in
        # the other file.
        self.adapter_clean()
        self.repo.write("ruff.toml", 'line-length = 100\n\n[lint]\nselect = ["E"]\n')
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        hits = self.findings_for("A004", findings)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["path"], "ruff.toml")
        self.assertIn("line-length = 100", hits[0]["message"])

    def test_a_standalone_ruff_toml_at_the_baseline_passes(self) -> None:
        self.adapter_clean()
        self.repo.write("ruff.toml", "line-length = 120\n")
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A004", findings), [])

    def test_silent_when_there_is_no_ruff_config_at_all(self) -> None:
        # A021 owns that gap; reporting it twice would double the backlog.
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.9"\n',
        )
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A004", findings), [])
        self.assertEqual(len(self.findings_for("A021", findings)), 1)

    def test_a_real_core_shaped_pyproject_parses(self) -> None:
        # Guards the lenient TOML parser against what the org actually ships:
        # sub-tables, inline tables, multi-line arrays and trailing comments.
        self.repo.clean()
        self.repo.write(
            "pyproject.toml",
            "\n".join(
                [
                    "[build-system]",
                    'requires = ["maturin>=1.0,<2.0"]',
                    "",
                    "[project]",
                    'name = "dcc-mcp-core"',
                    'version = "0.20.40" # x-release-please-version',
                    'requires-python = ">=3.7"',
                    "authors = [",
                    '    {name = "Hal Long", email = "hal.long@outlook.com"}',
                    "]",
                    "dependencies = [",
                    "    # a comment inside the array",
                    '    "dcc-mcp-server>=0.18.17,<1.0.0",',
                    "]",
                    "",
                    "[project.optional-dependencies]",
                    "test = [",
                    "    \"pytest>=8.3.0; python_version>='3.8'\",",
                    "]",
                    "",
                    "[tool.ruff]",
                    "line-length = 120",
                    'target-version = "py37"',
                    "",
                    "[tool.ruff.lint]",
                    'select = ["E", "F"]',
                    "",
                ]
            ),
        )
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A004", findings), [])


class TestA005RequiresPython(AdapterContractTestCase):
    def test_a_declared_range_passes(self) -> None:
        self.adapter_clean()
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A005", findings), [])

    def test_any_declared_value_is_accepted(self) -> None:
        """The rule is about visibility; the host owns the value."""
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'requires-python = ">=3.10"\n'
            'dependencies = ["dcc-mcp-core>=0.20.40"]\n'
            "\n[tool.ruff]\nline-length = 120\n",
        )
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A005", findings), [])

    def test_a_missing_declaration_warns(self) -> None:
        self.adapter_clean()
        self.repo.write(
            "pyproject.toml",
            "[project]\n"
            'name = "dcc-mcp-demo"\n'
            'dependencies = ["dcc-mcp-core>=0.20.40"]\n'
            "\n[tool.ruff]\nline-length = 120\n",
        )
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        hits = self.findings_for("A005", findings)
        self.assertEqual(len(hits), 1)
        self.assertIn("requires-python", hits[0]["message"])


class TestA006PreCommit(AdapterContractTestCase):
    def test_a_pre_commit_config_passes(self) -> None:
        self.adapter_clean()
        _, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(self.findings_for("A006", findings), [])

    def test_a_missing_config_warns(self) -> None:
        self.adapter_clean()
        (self.repo.root / ".pre-commit-config.yaml").unlink()
        code, findings = run_cli(self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT)
        self.assertEqual(code, 0)
        hits = self.findings_for("A006", findings)
        self.assertEqual(len(hits), 1)
        self.assertIn(".pre-commit-config.yaml", hits[0]["path"])


class TestA013DoctorModule(AdapterContractTestCase):
    """A013 — an install adapter ships a doctor self-check."""

    def install_surface(self) -> None:
        """Give the fixture an Install SOP surface without tripping A001."""
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            "from dcc_mcp_core.deployment import INSTALL_EXIT_OK\n",
        )

    def strict(self) -> list[dict]:
        _code, findings = run_cli(
            self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT
        )
        return findings

    def test_an_adapter_without_an_install_surface_is_skipped(self) -> None:
        self.adapter_clean()
        self.assertEqual(self.findings_for("A013", self.strict()), [])

    def test_an_install_module_without_a_doctor_warns(self) -> None:
        self.adapter_clean()
        self.install_surface()
        hits = self.findings_for("A013", self.strict())
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["severity"], "warning")
        self.assertEqual(hits[0]["path"], "src/dcc_mcp_demo/install.py")

    def test_a_doctor_module_satisfies_the_rule(self) -> None:
        self.adapter_clean()
        self.install_surface()
        self.repo.write("src/dcc_mcp_demo/doctor.py", "REPORT = {}\n")
        self.assertEqual(self.findings_for("A013", self.strict()), [])

    def test_a_doctor_package_satisfies_the_rule(self) -> None:
        self.adapter_clean()
        self.install_surface()
        self.repo.write("src/dcc_mcp_demo/doctor/__init__.py", "")
        self.assertEqual(self.findings_for("A013", self.strict()), [])

    def test_a_module_named_for_installing_is_surface_enough(self) -> None:
        """An adapter that has not adopted the shared symbols is still in scope."""
        self.adapter_clean()
        self.repo.write("src/dcc_mcp_demo/install.py", "STEPS = []\n")
        hits = self.findings_for("A013", self.strict())
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["path"], "src/dcc_mcp_demo/install.py")

    def test_an_unrelated_doctor_named_file_is_not_a_module(self) -> None:
        self.adapter_clean()
        self.install_surface()
        self.repo.write("src/dcc_mcp_demo/doctor_notes.md", "# doctor\n")
        self.assertEqual(len(self.findings_for("A013", self.strict())), 1)


class TestA014ReportValidates(AdapterContractTestCase):
    """A014 — a real report runs through validate_install_sop_report()."""

    def install_surface(self) -> None:
        self.repo.write(
            "src/dcc_mcp_demo/install.py",
            "from dcc_mcp_core.deployment import INSTALL_EXIT_OK\n",
        )

    def strict(self) -> list[dict]:
        _code, findings = run_cli(
            self.repo.root, "--profile", "strict", contract=ADAPTER_CONTRACT
        )
        return findings

    def test_an_adapter_without_an_install_surface_is_skipped(self) -> None:
        self.adapter_clean()
        self.assertEqual(self.findings_for("A014", self.strict()), [])

    def test_an_assembled_report_that_is_never_validated_warns(self) -> None:
        self.adapter_clean()
        self.install_surface()
        hits = self.findings_for("A014", self.strict())
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["severity"], "warning")
        self.assertEqual(hits[0]["path"], "tests")

    def test_validation_in_a_test_satisfies_the_rule(self) -> None:
        self.adapter_clean()
        self.install_surface()
        self.repo.write(
            "tests/test_report.py",
            "from dcc_mcp_core.deployment import validate_install_sop_report\n"
            "def test_report():\n"
            "    validate_install_sop_report(build())\n",
        )
        self.assertEqual(self.findings_for("A014", self.strict()), [])

    def test_validation_in_a_workflow_satisfies_the_rule(self) -> None:
        self.adapter_clean()
        self.install_surface()
        self.repo.write(
            ".github/workflows/ci.yml",
            "jobs:\n  check:\n    steps:\n      - run: python -c 'validate_install_sop_report(r)'\n",
        )
        self.assertEqual(self.findings_for("A014", self.strict()), [])

    def test_a_different_validator_does_not_satisfy_the_rule(self) -> None:
        self.adapter_clean()
        self.install_surface()
        self.repo.write("tests/test_report.py", "def test_report():\n    check(report)\n")
        self.assertEqual(len(self.findings_for("A014", self.strict())), 1)

    def test_a_longer_symbol_name_is_not_the_validator(self) -> None:
        self.adapter_clean()
        self.install_surface()
        self.repo.write(
            "tests/test_report.py", "def test_report():\n    validate_install_sop_report_v2(r)\n"
        )
        self.assertEqual(len(self.findings_for("A014", self.strict())), 1)


class TestMatrix(unittest.TestCase):
    def write_manifest(self, payload: dict) -> Path:
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return Path(handle.name)

    def emit(self, payload: dict) -> tuple[int, dict]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["--contract", CONTRACT, "--emit-matrix", str(self.write_manifest(payload))])
        return code, (json.loads(stdout.getvalue()) if stdout.getvalue().strip() else {})

    def test_defaults_are_applied_to_every_entry(self) -> None:
        code, matrix = self.emit(
            {
                "defaults": {"profile": "baseline", "fail_on": "error"},
                "repositories": [{"repository": "dcc-mcp/dcc-mcp-core"}],
            }
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            matrix["include"],
            [
                {
                    "key": "dcc-mcp-dcc-mcp-core",
                    "repository": "dcc-mcp/dcc-mcp-core",
                    "profile": "baseline",
                    "rules": "",
                    "skip_rules": "",
                    "error_rules": "",
                    "allow_extra": "",
                    "fail_on": "error",
                }
            ],
        )

    def test_per_repository_overrides_win(self) -> None:
        code, matrix = self.emit(
            {
                "defaults": {"profile": "baseline"},
                "repositories": [
                    {
                        "repository": "loonghao/vx",
                        "profile": "strict",
                        "error_rules": ["R008"],
                        "allow_extra": [".beads"],
                    }
                ],
            }
        )
        entry = matrix["include"][0]
        self.assertEqual(entry["profile"], "strict")
        self.assertEqual(entry["error_rules"], "R008")
        self.assertEqual(entry["allow_extra"], ".beads")

    def test_rejects_duplicate_repositories(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(
                [
                    "--contract",
                    CONTRACT,
                    "--emit-matrix",
                    str(
                        self.write_manifest(
                            {"repositories": [{"repository": "a/b"}, {"repository": "a/b"}]}
                        )
                    ),
                ]
            )
        self.assertEqual(code, 2)

    def test_rejects_an_empty_manifest(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(
                ["--contract", CONTRACT, "--emit-matrix", str(self.write_manifest({"repositories": []}))]
            )
        self.assertEqual(code, 2)


class TestAutomationWorkflowWiring(unittest.TestCase):
    def setUp(self) -> None:
        self.workflow = (ROOT / ".github/workflows/repo-contract.yml").read_text(encoding="utf-8")

    def test_call_and_dispatch_inputs_remain_identical(self) -> None:
        call = self.workflow.split("  workflow_call:\n", 1)[1].split("  workflow_dispatch:\n", 1)[0]
        dispatch = self.workflow.split("  workflow_dispatch:\n", 1)[1].split("\npermissions:\n", 1)[0]
        self.assertEqual(call.strip(), dispatch.strip())

    def test_inventory_step_remains_advisory_and_uses_sibling_checkout(self) -> None:
        step = self.workflow.split("      - name: Report automation inventory drift (advisory)\n", 1)[1]
        step = step.split("      - name:", 1)[0]
        self.assertIn("continue-on-error: true", step)
        self.assertIn("python contract-tooling/scripts/check_automation_contract.py", step)
        self.assertIn("--root repository", step)
        self.assertIn('REPOSITORY: ${{ github.repository }}', step)
        self.assertIn('--repository "$REPOSITORY"', step)
        self.assertNotIn("secrets.", step)
        self.assertNotIn("token", step.lower())

    def test_inventory_does_not_add_schedule_or_write_permissions(self) -> None:
        permissions = self.workflow.split("\npermissions:\n", 1)[1].split("\njobs:\n", 1)[0]
        self.assertEqual(permissions.strip(), "contents: read")
        self.assertNotIn("schedule:", self.workflow)
        self.assertNotIn("pull_request_target:", self.workflow)

    def test_inventory_changes_trigger_existing_test_workflow(self) -> None:
        workflow = (ROOT / ".github/workflows/profile-contract.yml").read_text(encoding="utf-8")
        for path in ("contract/**", "scripts/check_automation_contract.py", ".github/workflows/repo-contract.yml"):
            self.assertEqual(workflow.count(f'      - "{path}"'), 2, path)


if __name__ == "__main__":
    unittest.main()
