from __future__ import annotations

import hashlib
import json
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
FIXTURE = ROOT / "tests" / "fixtures" / "profile_contract.json"
# 130f12b added seven translations to the original English and Chinese contract.
# Keep the reviewed LF digest independent of the checker and its input.
FIXTURE_SHA256 = "2eca098980fa902e6745dcf6b5aca79414bb1d56e2f04cae664d411117048b59"


def canonical_lf(data: bytes) -> bytes:
    """Return the platform-independent byte representation frozen by the digest."""
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


class GitHubBlobRewriteTests(unittest.TestCase):
    """The blob -> raw rewrite, without touching the network."""

    def raw(self, url: str) -> str:
        from check_profile_contract import raw_equivalent

        return raw_equivalent(url)

    def test_blob_link_maps_onto_the_raw_host(self) -> None:
        self.assertEqual(
            self.raw(
                "https://github.com/dcc-mcp/dcc-mcp-core/blob/main/docs/guide/x.md"
            ),
            "https://raw.githubusercontent.com/dcc-mcp/dcc-mcp-core/main/docs/guide/x.md",
        )

    def test_owner_repo_ref_and_path_are_preserved(self) -> None:
        # The rewrite must prove the same file still exists, so only the host and
        # the `blob/` segment may change.
        url = "https://github.com/dcc-mcp/marketplace/blob/v1.2.3/a/b/c.json"
        self.assertEqual(
            self.raw(url),
            "https://raw.githubusercontent.com/dcc-mcp/marketplace/v1.2.3/a/b/c.json",
        )

    def test_a_non_main_ref_is_kept(self) -> None:
        self.assertEqual(
            self.raw("https://github.com/o/r/blob/develop/src/x.py"),
            "https://raw.githubusercontent.com/o/r/develop/src/x.py",
        )

    def test_non_blob_links_are_untouched(self) -> None:
        for url in (
            "https://github.com/dcc-mcp/dcc-mcp-core",
            "https://github.com/dcc-mcp/dcc-mcp-core/tree/main/docs",
            "https://example.com/a/b",
            "https://raw.githubusercontent.com/o/r/main/x.md",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.raw(url), url)

    def test_the_raw_form_passes_the_link_validator(self) -> None:
        from check_profile_contract import PROFILE_DIR, validate_link

        for url in (
            "https://github.com/dcc-mcp/dcc-mcp-core/blob/main/docs/guide/x.md",
            "https://github.com/dcc-mcp/marketplace/blob/main/marketplace.json",
        ):
            with self.subTest(url=url):
                error, public = validate_link(self.raw(url), PROFILE_DIR / "README.md")
                self.assertIsNone(error)
                self.assertEqual(public, self.raw(url))


class ProfileContractMutationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / "profile", self.root / "profile")
        shutil.copytree(ROOT / "scripts", self.root / "scripts")
        fixture_dir = self.root / "tests" / "fixtures"
        fixture_dir.mkdir(parents=True)
        shutil.copy2(FIXTURE, fixture_dir / FIXTURE.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def profile(self, name: str) -> Path:
        return self.root / "profile" / name

    def replace(self, path: Path, old: str, new: str, count: int = -1) -> None:
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, count), encoding="utf-8")

    def assert_checker_rejects(self) -> None:
        result = self.run_checker()
        output = result.stdout + result.stderr
        self.assertEqual(1, result.returncode, output)
        self.assertNotIn("Traceback", output)

    def run_checker(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(self.root / "scripts" / "check_profile_contract.py")],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_checker_rejects_cleanly(self, expected: str) -> None:
        result = self.run_checker()
        output = result.stdout + result.stderr
        self.assertEqual(1, result.returncode, output)
        self.assertNotIn("Traceback", output)
        self.assertIn(expected, output)

    def test_hidden_query_term_in_html_comment_is_rejected(self) -> None:
        path = self.profile("README.md")
        self.replace(path, "**Godot MCP**", "**Godot connector**", 1)
        path.write_text(
            path.read_text(encoding="utf-8") + "\n<!-- Godot MCP -->\n",
            encoding="utf-8",
        )
        self.assert_checker_rejects()

    def test_hidden_chinese_identity_in_html_comment_is_rejected(self) -> None:
        path = self.profile("README_zh.md")
        self.replace(path, "团结引擎", "Tuanjie Engine")
        path.write_text(
            path.read_text(encoding="utf-8") + "\n<!-- 团结引擎 -->\n", encoding="utf-8"
        )
        self.assert_checker_rejects()

    def test_wrong_row_owner_with_correct_decoy_elsewhere_is_rejected(self) -> None:
        path = self.profile("README.md")
        self.replace(
            path,
            "[`dcc-mcp-godot`](https://github.com/dcc-mcp/dcc-mcp-godot)",
            "[`dcc-mcp-godot`](https://github.com/microsoft/vscode)",
            1,
        )
        path.write_text(
            path.read_text(encoding="utf-8")
            + "\n[Godot owner decoy](https://github.com/dcc-mcp/dcc-mcp-godot)\n",
            encoding="utf-8",
        )
        self.assert_checker_rejects()

    def test_duplicate_application_row_is_rejected(self) -> None:
        path = self.profile("README.md")
        marker = "| Godot | [Control Godot with AI](https://dcc-mcp.github.io/control/godot) | [`dcc-mcp-godot`](https://github.com/dcc-mcp/dcc-mcp-godot) |"
        duplicate = "| Godot | [Control Godot elsewhere](https://dcc-mcp.github.io/control/godot) | [wrong](https://github.com/microsoft/vscode) |"
        self.replace(path, marker, marker + "\n" + duplicate, 1)
        self.assert_checker_rejects()

    def test_missing_application_row_is_rejected(self) -> None:
        path = self.profile("README.md")
        marker = "| Godot | [Control Godot with AI](https://dcc-mcp.github.io/control/godot) | [`dcc-mcp-godot`](https://github.com/dcc-mcp/dcc-mcp-godot) |\n"
        self.replace(path, marker, "", 1)
        self.assert_checker_rejects()

    def test_duplicate_visible_identity_heading_is_rejected(self) -> None:
        path = self.profile("README.md")
        path.write_text(
            path.read_text(encoding="utf-8") + "\n# DCC MCP\n", encoding="utf-8"
        )
        self.assert_checker_rejects()

    def test_unchecked_extra_profile_is_rejected(self) -> None:
        shutil.copy2(self.profile("README.md"), self.profile("README_extra.md"))
        self.assert_checker_rejects_cleanly("profile inventory mismatch")

    def test_english_copy_cannot_replace_a_localized_profile(self) -> None:
        shutil.copy2(self.profile("README.md"), self.profile("README_es.md"))
        self.assert_checker_rejects_cleanly(
            "README_es.md: expected exactly one visible H2 'Puntos de entrada para Agent'"
        )

    def test_coordinated_production_query_constant_change_is_rejected(self) -> None:
        self.replace(self.profile("README.md"), "Godot MCP", "Godot connector")
        self.replace(self.profile("README_zh.md"), "Godot MCP", "Godot connector")
        checker = self.root / "scripts" / "check_profile_contract.py"
        checker_text = checker.read_text(encoding="utf-8")
        if "Godot MCP" in checker_text:
            checker.write_text(
                checker_text.replace("Godot MCP", "Godot connector"), encoding="utf-8"
            )
        self.assert_checker_rejects()

    def test_contract_fixture_is_reviewer_independent(self) -> None:
        fixture_bytes = FIXTURE.read_bytes()
        self.assertEqual(
            FIXTURE_SHA256, hashlib.sha256(canonical_lf(fixture_bytes)).hexdigest()
        )
        crlf_bytes = fixture_bytes.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        self.assertEqual(
            FIXTURE_SHA256, hashlib.sha256(canonical_lf(crlf_bytes)).hexdigest()
        )
        contract = json.loads(fixture_bytes)
        translations = ("zh", "ja", "ko", "de", "fr", "es", "pt", "ru")
        self.assertEqual(
            {"README.md"} | {f"README_{lang}.md" for lang in translations},
            set(contract["profiles"]),
        )
        self.assertIn("Godot MCP", contract["visible_query_terms"])
        self.assertEqual(
            [
                "Godot",
                "https://dcc-mcp.github.io/control/godot",
                "https://github.com/dcc-mcp/dcc-mcp-godot",
            ],
            contract["profiles"]["README.md"]["rows"][-1],
        )

    def test_hidden_html_never_satisfies_a_visible_query_term(self) -> None:
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        mutated = original.replace("**Godot MCP**", "**Godot connector**", 1)
        hidden_variants = (
            "<span hidden>Godot MCP</span>",
            '<DIV ArIa-HiDdEn = " TrUe "><section>Godot MCP</section></DIV>',
            "<div hidden>\n\nGodot MCP\n\n</div>",
            '<div style=" DISPLAY : none ; color: red"><span>Godot MCP</span></div>',
            '<div style="visibility : HIDDEN"><span>Godot MCP</span></div>',
            "<template><span>Godot MCP</span></template>",
            "<noscript>Godot MCP</noscript>",
            "<script>Godot MCP</script>",
            "<style>.result { content: 'Godot MCP'; }</style>",
            "&lt;span hidden&gt;Godot MCP&lt;/span&gt;",
            "&lt;script&gt;Godot MCP&lt;/script&gt;",
        )
        for variant in hidden_variants:
            with self.subTest(variant=variant):
                path.write_text(mutated + f"\n{variant}\n", encoding="utf-8")
                self.assert_checker_rejects()
        path.write_text(original, encoding="utf-8")

    def test_deceptive_hidden_required_term_is_rejected_even_when_visible(self) -> None:
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        path.write_text(
            original + '\n<div aria-hidden="true"><span>Godot MCP</span></div>\n',
            encoding="utf-8",
        )
        self.assert_checker_rejects()

    def test_deceptive_escaped_comment_is_rejected_with_visible_identity(self) -> None:
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        path.write_text(original + "\n&lt;!-- Godot MCP --&gt;\n", encoding="utf-8")
        self.assert_checker_rejects()

    def test_css_hidden_variants_are_rejected_with_visible_identity(self) -> None:
        variants = (
            '&lt;div style="display:/**/none"&gt;Godot MCP&lt;/div&gt;',
            '&lt;div style="display:none ! important"&gt;Godot MCP&lt;/div&gt;',
            '&lt;div style="d\\69 splay: \\6e one"&gt;Godot MCP&lt;/div&gt;',
            '&lt;div style="visibility: h\\69 dden"&gt;Godot MCP&lt;/div&gt;',
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for variant in variants:
            with self.subTest(variant=variant):
                path.write_text(original + f"\n{variant}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(
                    "deceptive hidden identity 'Godot MCP'"
                )
        path.write_text(original, encoding="utf-8")

    def test_duplicate_visibility_declarations_fail_closed(self) -> None:
        variants = (
            "display:none!important;display:block",
            "display:none ! important;display:block",
            "display:block;display:none!important",
            "visibility:hidden!important;visibility:visible",
            "visibility:visible;visibility:hidden ! important",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for style in variants:
            with self.subTest(style=style):
                hidden = f'&lt;div style="{style}"&gt;Godot MCP&lt;/div&gt;'
                path.write_text(original + f"\n{hidden}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(
                    "deceptive hidden identity 'Godot MCP'"
                )
        path.write_text(original, encoding="utf-8")

    def test_escaped_unsupported_visibility_styles_fail_closed(self) -> None:
        variants = (
            "opacity:0",
            "opacity:.0",
            "opacity:0.0!important",
            "opac\\69ty:0",
            "opacity:0;opacity:1",
            "opacity:1;opacity:0",
            "filter:opacity(0)",
            "clip-path:inset(100%)",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        mutated = original.replace("**Godot MCP**", "**Godot connector**", 1)
        self.assertNotEqual(original, mutated)
        for style in variants:
            with self.subTest(style=style):
                markup = f'&lt;p style="{style}"&gt;Godot MCP&lt;/p&gt;'
                path.write_text(mutated + f"\n{markup}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(
                    "missing visible discovery identity 'Godot MCP'"
                )
        path.write_text(original, encoding="utf-8")

    def test_closed_details_body_is_hidden(self) -> None:
        variants = (
            "<details><summary>More</summary>Godot MCP</details>",
            "&lt;details&gt;&lt;summary&gt;More&lt;/summary&gt;Godot MCP&lt;/details&gt;",
            "<details open><summary>Outer</summary><details><summary>Inner</summary>Godot MCP</details></details>",
            "&lt;details&gt;&lt;summary&gt;Outer&lt;/summary&gt;&lt;details open&gt;&lt;summary&gt;Inner&lt;/summary&gt;Godot MCP&lt;/details&gt;&lt;/details&gt;",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        mutated = original.replace("**Godot MCP**", "**Godot connector**", 1)
        self.assertNotEqual(original, mutated)
        for markup in variants:
            with self.subTest(markup=markup):
                path.write_text(mutated + f"\n{markup}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(
                    "missing visible discovery identity 'Godot MCP'"
                )
        path.write_text(original, encoding="utf-8")

    def test_closed_details_headings_do_not_satisfy_contract(self) -> None:
        cases = (
            ("# DCC MCP", "expected exactly one visible H1 identity 'DCC MCP'"),
            (
                "## Agent entry points",
                "expected exactly one visible H2 'Agent entry points'",
            ),
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for heading, reason in cases:
            with self.subTest(heading=heading):
                mutated = original.replace(heading, "", 1)
                self.assertNotEqual(original, mutated)
                hidden_heading = (
                    f"<details><summary>More</summary>\n\n{heading}\n\n</details>"
                )
                path.write_text(mutated + f"\n{hidden_heading}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(reason)
        path.write_text(original, encoding="utf-8")

    def test_only_first_closed_details_summary_is_visible(self) -> None:
        variants = (
            "<details><summary>First</summary><summary>Godot MCP</summary></details>",
            "&lt;details&gt;&lt;summary&gt;First&lt;/summary&gt;&lt;summary&gt;Godot MCP&lt;/summary&gt;&lt;/details&gt;",
            "<details open><summary>Outer</summary><details><summary>First</summary><summary>Godot MCP</summary></details></details>",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        mutated = original.replace("**Godot MCP**", "**Godot connector**", 1)
        self.assertNotEqual(original, mutated)
        for markup in variants:
            with self.subTest(markup=markup):
                path.write_text(mutated + f"\n{markup}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(
                    "missing visible discovery identity 'Godot MCP'"
                )
        path.write_text(original, encoding="utf-8")

    def test_open_details_headings_satisfy_contract(self) -> None:
        headings = ("# DCC MCP", "## Agent entry points")
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for heading in headings:
            with self.subTest(heading=heading):
                mutated = original.replace(heading, "", 1)
                self.assertNotEqual(original, mutated)
                visible_heading = (
                    f"<details open><summary>More</summary>\n\n{heading}\n\n</details>"
                )
                path.write_text(mutated + f"\n{visible_heading}\n", encoding="utf-8")
                result = self.run_checker()
                output = result.stdout + result.stderr
                self.assertEqual(0, result.returncode, output)
                self.assertNotIn("Traceback", output)
        path.write_text(original, encoding="utf-8")

    def test_details_summary_and_open_body_are_visible(self) -> None:
        variants = (
            "<details><summary>Godot MCP</summary>More</details>",
            "<details><p>Hidden body</p><summary>Godot MCP</summary></details>",
            "&lt;details&gt;&lt;summary&gt;Godot MCP&lt;/summary&gt;More&lt;/details&gt;",
            "<details open><summary>More</summary>Godot MCP</details>",
            "&lt;details open&gt;&lt;summary&gt;More&lt;/summary&gt;Godot MCP&lt;/details&gt;",
            "<details open><summary>First</summary><summary>Godot MCP</summary></details>",
            "<details open><summary>Outer</summary><details open><summary>Inner</summary>Godot MCP</details></details>",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        mutated = original.replace("**Godot MCP**", "**Godot connector**", 1)
        self.assertNotEqual(original, mutated)
        for markup in variants:
            with self.subTest(markup=markup):
                path.write_text(mutated + f"\n{markup}\n", encoding="utf-8")
                result = self.run_checker()
                output = result.stdout + result.stderr
                self.assertEqual(0, result.returncode, output)
                self.assertNotIn("Traceback", output)
        path.write_text(original, encoding="utf-8")

    def test_duplicate_visibility_attributes_fail_closed(self) -> None:
        variants = (
            'style="display:none" style="display:block"',
            'style="display:block" style="display:none"',
            'aria-hidden="true" aria-hidden="false"',
            'hidden="hidden" hidden=""',
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        mutated = original.replace("**Godot MCP**", "**Godot connector**", 1)
        self.assertNotEqual(original, mutated)
        for attributes in variants:
            with self.subTest(attributes=attributes):
                hidden = f"&lt;div {attributes}&gt;Godot MCP&lt;/div&gt;"
                path.write_text(mutated + f"\n{hidden}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(
                    "missing visible discovery identity 'Godot MCP'"
                )
        path.write_text(original, encoding="utf-8")

    def test_generic_and_double_escaped_hidden_markup_fails_closed(self) -> None:
        variants = (
            '&lt;p style="display:none" style="display:block"&gt;Godot MCP&lt;/p&gt;',
            "&lt;p style='display:none' style='display:block'&gt;Godot MCP&lt;/p&gt;",
            '&lt;a aria-hidden="true" aria-hidden="false"&gt;Godot MCP&lt;/a&gt;',
            "&lt;P ARIA-HIDDEN='true' aria-hidden='false'&gt;Godot MCP&lt;/P&gt;",
            '&lt;p hidden="hidden" hidden=""&gt;Godot MCP&lt;/p&gt;',
            '&lt;p hidden="" hidden="hidden"&gt;Godot MCP&lt;/p&gt;',
            '&lt;p&gt;&lt;a style="display:none" style="display:block"&gt;Godot MCP&lt;/a&gt;&lt;/p&gt;',
            '&lt;p class="one"class="two" id="one"id="two" style=&quot;display:none&quot; style=&quot;display:block&quot;&gt;Godot MCP&lt;/p&gt;',
            '&amp;lt;p style="display:none" style="display:block"&amp;gt;Godot MCP&amp;lt;/p&amp;gt;',
            '&amp;lt;a aria-hidden="true" aria-hidden="false"&amp;gt;Godot MCP&amp;lt;/a&amp;gt;',
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        mutated = original.replace("**Godot MCP**", "**Godot connector**", 1)
        self.assertNotEqual(original, mutated)
        for markup in variants:
            with self.subTest(markup=markup):
                path.write_text(mutated + f"\n{markup}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(
                    "missing visible discovery identity 'Godot MCP'"
                )
        path.write_text(original, encoding="utf-8")

    def test_malformed_escaped_comment_fails_without_traceback(self) -> None:
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        path.write_text(original + "\n&lt;!-- Godot MCP --!&gt;\n", encoding="utf-8")
        self.assert_checker_rejects_cleanly("deceptive hidden identity 'Godot MCP'")

    def test_public_url_canonicalization_aliases_are_rejected(self) -> None:
        aliases = (
            "https://github.com:443/dcc-mcp",
            "https://github.com:8443/dcc-mcp",
            "https://github.com/dcc-mcp/../dcc-mcp",
            "https://github.com//dcc-mcp",
            "https://github.com./dcc-mcp",
            "https://GitHub.com/dcc-mcp",
            "https://éxample.com/support",
            "https://github.com/dcc-mcp/%2e%2e/dcc-mcp",
            "https://github.com/dcc-mcp/%2Fowner",
            "https://github.com/dcc-mcp/%5Cowner",
            "https://github.com/%64cc-mcp",
            "https://github.com/dcc-mcp/%00owner",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for index, alias in enumerate(aliases):
            with self.subTest(alias=alias):
                path.write_text(
                    original + f"\n[Alias {index}]({alias})\n", encoding="utf-8"
                )
                self.assert_checker_rejects()
        path.write_text(original, encoding="utf-8")

    def test_malformed_and_non_domain_public_urls_are_rejected(self) -> None:
        aliases = (
            "https://example.com/%GG",
            "https://example.com/%",
            "https://example.com/%2",
            "https://127.0.0.1/",
            "https://8.8.8.8/",
            "https://[::1]/",
            "https://2130706433/",
            "https://0x7f000001/",
            "https://0177.0.0.1/",
            "https://127.1/",
            "https://localhost/",
            "https://service.local/",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for index, alias in enumerate(aliases):
            with self.subTest(alias=alias):
                path.write_text(
                    original + f"\n[Alias {index}]({alias})\n", encoding="utf-8"
                )
                self.assert_checker_rejects_cleanly("README.md:")
        path.write_text(original, encoding="utf-8")

    def test_malformed_url_syntax_is_rejected_without_traceback(self) -> None:
        aliases = (
            ("https://[::1", "invalid URL syntax"),
            ("https://user@[::1", "invalid URL syntax"),
            ("https://[]/", "invalid URL syntax"),
            ("https://example.com:notaport/", "invalid port in link"),
            ("https://example.com:99999/", "invalid port in link"),
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for alias, reason in aliases:
            with self.subTest(alias=alias):
                anchor = f'<a href="{alias}">Malformed</a>'
                path.write_text(original + f"\n{anchor}\n", encoding="utf-8")
                self.assert_checker_rejects_cleanly(reason)
        path.write_text(original, encoding="utf-8")

    def test_redirect_targets_are_rejected_before_dispatch(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        self.assertIn("SafeRedirectHandler", checker)
        handler_type = checker["SafeRedirectHandler"]
        unsafe_targets = (
            "http://127.0.0.1/private",
            "https://127.0.0.1/private",
            "https://localhost/private",
            "https://user:password@example.com/private",
            "https://example.com:443/private",
            "https://example.com/%GG",
            "https://[::1",
            "\thttps://example.com/private",
            "https://example.com/\tprivate",
            "https://example.com/\r\nprivate",
        )
        request = urllib.request.Request("https://example.com/start")
        with mock.patch.object(
            urllib.request.HTTPRedirectHandler,
            "redirect_request",
            return_value=object(),
        ) as dispatch:
            for target in unsafe_targets:
                with self.subTest(target=target):
                    handler = handler_type()
                    with self.assertRaisesRegex(
                        urllib.error.HTTPError, "unsafe redirect"
                    ):
                        handler.redirect_request(
                            request, None, 302, "Found", {}, target
                        )
            dispatch.assert_not_called()

    def test_special_use_hostnames_are_rejected(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        validate_link = checker["validate_link"]
        profile = ROOT / "profile" / "README.md"
        hosts = (
            "service.example",
            "service.home.arpa",
            "service.onion",
            "localtest.me",
            "sub.localtest.me",
        )
        for host in hosts:
            with self.subTest(host=host):
                error, public_url = validate_link(f"https://{host}/", profile)
                self.assertIsNone(public_url)
                self.assertIsNotNone(error)
                self.assertIn("special-use hostname", error)

    def test_non_public_dns_answers_fail_before_network_io(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        self.assertIn("socket", checker)
        unsafe_addresses = (
            "127.0.0.1",
            "10.0.0.1",
            "169.254.1.1",
            "192.0.2.1",
            "224.0.0.1",
            "0.0.0.0",
            "::1",
            "fc00::1",
            "fe80::1",
            "ff02::1",
        )
        for address in unsafe_addresses:
            with self.subTest(address=address):
                with (
                    mock.patch.dict(
                        checker["resolve_public_addresses"].__globals__,
                        {
                            "run_isolated_dns_lookup": mock.Mock(
                                return_value=([address], None)
                            )
                        },
                    ),
                    mock.patch.object(
                        checker["urllib"].request, "build_opener"
                    ) as opener,
                ):
                    error = checker["check_url"]("https://example.com/start")
                self.assertIsNotNone(error)
                self.assertIn("non-public address", error)
                opener.assert_not_called()

    def test_anycast_answer_variance_is_accepted(self) -> None:
        # github.com publishes a single A record whose value depends on the
        # anycast view of the resolving upstream, and publishes no AAAA record.
        # Two consecutive lookups therefore return disjoint singleton sets for a
        # perfectly valid host; rejecting that is a false positive, not a
        # defence.
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        pinned: dict[str, frozenset[str]] = {}
        answers = [(["20.205.243.166"], None), (["172.182.252.133"], None)]
        with mock.patch.dict(
            checker["resolve_public_addresses"].__globals__,
            {"run_isolated_dns_lookup": mock.Mock(side_effect=answers)},
        ):
            error = checker["verify_public_url_before_io"](
                "https://github.com/dcc-mcp/dcc-mcp-core", pinned
            )
        self.assertIsNone(error)
        self.assertEqual(
            {"20.205.243.166", "172.182.252.133"}, set(pinned["github.com"])
        )

    def test_anycast_variance_cannot_smuggle_a_non_public_address(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        pinned: dict[str, frozenset[str]] = {}
        answers = [(["93.184.216.34"], None), (["10.0.0.1"], None)]
        with mock.patch.dict(
            checker["resolve_public_addresses"].__globals__,
            {"run_isolated_dns_lookup": mock.Mock(side_effect=answers)},
        ):
            error = checker["verify_public_url_before_io"](
                "https://example.com/start", pinned
            )
        self.assertIsNotNone(error)
        self.assertIn("non-public address", error)
        self.assertEqual({"93.184.216.34"}, set(pinned["example.com"]))

    def test_unbounded_dns_answer_set_is_rejected(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        limit = checker["MAX_DNS_ADDRESSES"]
        pinned: dict[str, frozenset[str]] = {}
        answers = [
            ([f"93.184.216.{index}" for index in range(1, limit + 1)], None),
            ([f"93.184.216.{limit + 1}"], None),
        ]
        with mock.patch.dict(
            checker["resolve_public_addresses"].__globals__,
            {"run_isolated_dns_lookup": mock.Mock(side_effect=answers)},
        ):
            error = checker["verify_public_url_before_io"](
                "https://example.com/start", pinned
            )
        self.assertIsNotNone(error)
        self.assertIn("DNS resolution is unstable", error)

    def test_dns_timeout_terminates_worker_process(self) -> None:
        checker_path = ROOT / "scripts" / "check_profile_contract.py"
        blocked_worker = "import time; time.sleep(2)"
        driver = (
            "import runpy, sys\n"
            f"checker = runpy.run_path({str(checker_path)!r})\n"
            "addresses, error = checker['resolve_public_addresses'](\n"
            "    'example.com',\n"
            f"    worker_command=[sys.executable, '-c', {blocked_worker!r}],\n"
            "    timeout_seconds=0.2,\n"
            ")\n"
            "print(error)\n"
            "raise SystemExit(0 if addresses is None and error and "
            "'timed out' in error else 2)\n"
        )
        started = time.monotonic()
        result = subprocess.run(
            [sys.executable, "-c", driver],
            capture_output=True,
            text=True,
            check=False,
            timeout=1.5,
        )
        elapsed = time.monotonic() - started
        output = result.stdout + result.stderr
        self.assertEqual(0, result.returncode, output)
        self.assertLess(elapsed, 1.5, output)
        self.assertNotIn("Traceback", output)

    def test_mixed_public_and_non_public_dns_answers_fail_closed(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        mixed_answers = ["93.184.216.34", "127.0.0.1"]
        with (
            mock.patch.dict(
                checker["resolve_public_addresses"].__globals__,
                {
                    "run_isolated_dns_lookup": mock.Mock(
                        return_value=(mixed_answers, None)
                    )
                },
            ),
            mock.patch.object(checker["urllib"].request, "build_opener") as opener,
        ):
            error = checker["check_url"]("https://example.com/start")
        self.assertIsNotNone(error)
        self.assertIn("non-public address", error)
        opener.assert_not_called()

    def test_bound_https_transport_preserves_origin_identity(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        self.assertIn("BoundHTTPSConnection", checker)
        connection_type = checker["BoundHTTPSConnection"]

        class RecordingSocket:
            def __init__(self) -> None:
                self.connected_to = None
                self.sent = bytearray()

            def settimeout(self, _timeout) -> None:
                pass

            def connect(self, address) -> None:
                self.connected_to = address

            def sendall(self, data) -> None:
                self.sent.extend(data)

            def close(self) -> None:
                pass

        class RecordingContext:
            def __init__(self) -> None:
                self.server_hostname = None

            def wrap_socket(self, sock, *, server_hostname):
                self.server_hostname = server_hostname
                return sock

        transport_socket = RecordingSocket()
        tls_context = RecordingContext()
        pins = {"example.com": frozenset({"93.184.216.34"})}
        production_handler = checker["BoundHTTPSHandler"](pins)
        self.assertTrue(production_handler._context.check_hostname)
        with (
            mock.patch.object(
                checker["socket"], "socket", return_value=transport_socket
            ),
            mock.patch.object(
                checker["socket"],
                "getaddrinfo",
                side_effect=AssertionError("transport performed an independent lookup"),
            ),
        ):
            connection = connection_type(
                "example.com", pins, timeout=3, context=tls_context
            )
            connection.connect()
            connection.request("GET", "/health")

        self.assertEqual(("93.184.216.34", 443), transport_socket.connected_to)
        self.assertEqual("example.com", tls_context.server_hostname)
        self.assertIn(b"Host: example.com\r\n", bytes(transport_socket.sent))

    def test_redirect_loops_and_hop_overflow_fail_before_dispatch(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))
        self.assertIn("SafeRedirectHandler", checker)
        handler_type = checker["SafeRedirectHandler"]
        max_hops = checker["MAX_REDIRECT_HOPS"]
        request = urllib.request.Request("https://example.com/start")
        with (
            mock.patch.dict(
                checker["resolve_public_addresses"].__globals__,
                {
                    "run_isolated_dns_lookup": mock.Mock(
                        return_value=(["93.184.216.34"], None)
                    )
                },
            ),
            mock.patch.object(
                urllib.request.HTTPRedirectHandler,
                "redirect_request",
                return_value=object(),
            ) as dispatch,
        ):
            loop_handler = handler_type()
            with self.assertRaisesRegex(urllib.error.HTTPError, "redirect loop"):
                loop_handler.redirect_request(
                    request, None, 302, "Found", {}, request.full_url
                )
            dispatch.assert_not_called()

            overflow_handler = handler_type()
            for index in range(max_hops):
                overflow_handler.redirect_request(
                    request,
                    None,
                    302,
                    "Found",
                    {},
                    f"https://example.com/hop-{index}",
                )
            dispatched = dispatch.call_count
            with self.assertRaisesRegex(urllib.error.HTTPError, "too many redirects"):
                overflow_handler.redirect_request(
                    request,
                    None,
                    302,
                    "Found",
                    {},
                    "https://example.com/overflow",
                )
            self.assertEqual(dispatched, dispatch.call_count)

    def test_final_redirect_url_is_validated(self) -> None:
        checker = runpy.run_path(str(ROOT / "scripts" / "check_profile_contract.py"))

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _size):
                return b""

            def geturl(self):
                return "http://127.0.0.1/private"

        class Opener:
            def open(self, *_args, **_kwargs):
                return Response()

        with (
            mock.patch.dict(
                checker["resolve_public_addresses"].__globals__,
                {
                    "run_isolated_dns_lookup": mock.Mock(
                        return_value=(["93.184.216.34"], None)
                    )
                },
            ),
            mock.patch.object(
                checker["urllib"].request, "urlopen", return_value=Response()
            ),
            mock.patch.object(
                checker["urllib"].request, "build_opener", return_value=Opener()
            ),
        ):
            error = checker["check_url"]("https://example.com/start")
        self.assertIsNotNone(error)
        self.assertIn("unsafe redirect", error)

    def test_local_path_canonicalization_aliases_are_rejected(self) -> None:
        aliases = (
            "%2e%2e/README.md",
            "%2e%2e%2fREADME.md",
            "%2e%2e%5cREADME.md",
            "%2Fetc/passwd",
            "C:/Windows/System32/config",
            "//server/share/file.md",
            "\\\\server\\share\\file.md",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for index, alias in enumerate(aliases):
            with self.subTest(alias=alias):
                path.write_text(
                    original + f"\n[Local alias {index}]({alias})\n", encoding="utf-8"
                )
                self.assert_checker_rejects()
        path.write_text(original, encoding="utf-8")

    def test_query_and_fragment_aliases_are_rejected(self) -> None:
        aliases = (
            "https://github.com/dcc-mcp/core?x=1",
            "https://github.com/dcc-mcp/core#x",
            "./README_zh.md#x",
            "#x",
        )
        path = self.profile("README.md")
        original = path.read_text(encoding="utf-8")
        for index, alias in enumerate(aliases):
            with self.subTest(alias=alias):
                path.write_text(
                    original + f"\n[Alias {index}]({alias})\n", encoding="utf-8"
                )
                self.assert_checker_rejects()
        path.write_text(original, encoding="utf-8")

    def test_unsafe_and_ambiguous_urls_are_rejected(self) -> None:
        unsafe_urls = (
            "javascript:alert(1)",
            "data:text/html;base64,PHNjcmlwdD4=",
            "file:///etc/passwd",
            "mailto:support@example.com",
            "custom:payload",
            "https://user:password@example.com/support",
            "https://example.com/%0Aevil",
            "https://ｅxample.com/support",
            "https:\\example.com/support",
        )
        for index, url in enumerate(unsafe_urls):
            with self.subTest(url=url):
                path = self.profile("README.md")
                original = path.read_text(encoding="utf-8")
                path.write_text(
                    original + f"\n[Unsafe support {index}]({url})\n", encoding="utf-8"
                )
                try:
                    self.assert_checker_rejects()
                finally:
                    path.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
