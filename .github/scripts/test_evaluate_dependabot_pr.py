#!/usr/bin/env python3
"""Unit tests for .github/scripts/evaluate-dependabot-pr.py."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SCRIPT_PATH = Path(__file__).resolve().parent / "evaluate-dependabot-pr.py"
_SPEC = importlib.util.spec_from_file_location("evaluate_dependabot_pr", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
mod = importlib.util.module_from_spec(_SPEC)
sys.modules["evaluate_dependabot_pr"] = mod
_SPEC.loader.exec_module(mod)


SHA_OK = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2"
SHA_OTHER = "9999999999999999999999999999999999999999"


def make_gate(
    *,
    pr_number: int = 42,
    head_sha: str = SHA_OK,
    coverage_percent: float = 85.2,
    passed: bool | None = None,
) -> dict:
    return {
        "pr_number": pr_number,
        "head_sha": head_sha,
        "coverage_percent": coverage_percent,
        "threshold": 80.0,
        "passed": (coverage_percent > 80.0) if passed is None else passed,
    }


def make_pr(
    *,
    state: str = "open",
    author: str = "dependabot[bot]",
    head_sha: str = SHA_OK,
) -> dict:
    return {
        "number": 42,
        "state": state,
        "user": {"login": author},
        "head": {"sha": head_sha},
    }


def make_commit(
    message: str,
    *,
    sha: str = SHA_OK,
    author_login: str | None = "dependabot[bot]",
    committer_login: str | None = "web-flow",
    author_email: str = "49699333+dependabot[bot]@users.noreply.github.com",
    committer_email: str = "noreply@github.com",
) -> dict:
    return {
        "sha": sha,
        "author": {"login": author_login} if author_login is not None else None,
        "committer": {"login": committer_login} if committer_login is not None else None,
        "commit": {
            "message": message,
            "author": {"name": "dependabot[bot]", "email": author_email},
            "committer": {"name": "GitHub", "email": committer_email},
        },
    }


def make_dependabot_message(deps: list[tuple[str, str, str]], *, extra_markdown: str = "") -> str:
    lines = ["build(deps): bump dependencies", ""]
    if extra_markdown:
        lines.append(extra_markdown)
        lines.append("")
    lines.extend(
        [
            "Signed-off-by: dependabot[bot] <support@github.com>",
            "",
            "---",
            "updated-dependencies:",
        ]
    )
    for name, version, update_type in deps:
        lines.extend(
            [
                f"- dependency-name: {name}",
                f"  dependency-version: {version}",
                "  dependency-type: direct:production",
                f"  update-type: {update_type}",
            ]
        )
    lines.append("...")
    return "\n".join(lines)


def make_alert(
    *,
    number: int = 7,
    state: str = "open",
    package_name: str = "io.netty:netty-handler",
    first_patched: str | None = "4.1.118.Final",
    ghsa_id: str = "GHSA-aaaa-bbbb-cccc",
    cve_id: str | None = "CVE-2026-12345",
    severity: str = "high",
) -> dict:
    return {
        "number": number,
        "state": state,
        "dependency": {
            "package": {
                "ecosystem": "maven",
                "name": package_name,
            }
        },
        "security_advisory": {
            "ghsa_id": ghsa_id,
            "cve_id": cve_id,
            "severity": severity,
        },
        "security_vulnerability": {
            "package": {
                "ecosystem": "maven",
                "name": package_name,
            },
            "severity": severity,
            "first_patched_version": {"identifier": first_patched} if first_patched is not None else None,
        },
    }


class VersionComparisonTests(unittest.TestCase):
    def test_numeric_and_maven_versions(self) -> None:
        self.assertEqual(mod.compare_versions("4.1.118.Final", "4.1.118.Final"), 0)
        self.assertEqual(mod.compare_versions("4.1.118.Final", "4.1.118"), 0)
        self.assertEqual(mod.compare_versions("4.1.119.Final", "4.1.118.Final"), 1)
        self.assertEqual(mod.compare_versions("4.1.117.Final", "4.1.118.Final"), -1)
        self.assertEqual(mod.compare_versions("2.18.10", "2.18.2"), 1)
        self.assertEqual(mod.compare_versions("2.18.2", "2.18.10"), -1)
        self.assertEqual(mod.compare_versions("v8.0.2", "8.0.0"), 1)
        self.assertEqual(mod.compare_versions("1.2.3", "1.2.3.0"), 0)
        self.assertEqual(mod.compare_versions("1.2.3.1", "1.2.3"), 1)

    def test_prerelease_and_postrelease_ordering(self) -> None:
        self.assertEqual(mod.compare_versions("2.0.0-SNAPSHOT", "2.0.0-alpha.1"), -1)
        self.assertEqual(mod.compare_versions("2.0.0-alpha.1", "2.0.0-beta.1"), -1)
        self.assertEqual(mod.compare_versions("2.0.0-beta.1", "2.0.0-M1"), -1)
        self.assertEqual(mod.compare_versions("2.0.0-M1", "2.0.0-rc.1"), -1)
        self.assertEqual(mod.compare_versions("2.0.0-rc.1", "2.0.0"), -1)
        self.assertEqual(mod.compare_versions("2.0.0", "2.0.0-rc.1"), 1)
        self.assertEqual(mod.compare_versions("2.0.0-rc.1", "2.0.0-rc.2"), -1)
        self.assertEqual(mod.compare_versions("2.0.0.RELEASE", "2.0.0"), 0)
        self.assertEqual(mod.compare_versions("2.0.0-sp1", "2.0.0"), 1)


class MetadataParserTests(unittest.TestCase):
    def test_ignores_markdown_horizontal_rule_before_yaml_trailer(self) -> None:
        msg = make_dependabot_message(
            [("io.netty:netty-handler", '"4.1.118.Final"', "version-update:semver-patch")],
            extra_markdown="Release notes\n---\nSome changelog entry",
        )
        deps = mod.parse_dependabot_metadata([msg])
        self.assertEqual(len(deps), 1)
        self.assertEqual(deps[0].name, "io.netty:netty-handler")
        self.assertEqual(deps[0].version, "4.1.118.Final")
        self.assertEqual(deps[0].update_type, "version-update:semver-patch")

    def test_parses_grouped_dependencies(self) -> None:
        msg = make_dependabot_message(
            [
                ("org.springframework.boot:spring-boot-dependencies", "4.1.4", "version-update:semver-patch"),
                ("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-minor"),
            ]
        )
        deps = mod.parse_dependabot_metadata([msg])
        self.assertEqual(len(deps), 2)
        self.assertEqual([d.name for d in deps], [
            "org.springframework.boot:spring-boot-dependencies",
            "io.netty:netty-handler",
        ])


class EvaluateDependabotPrTests(unittest.TestCase):
    def test_routine_update_with_zero_open_alerts_skips(self) -> None:
        commit = make_commit(
            make_dependabot_message([("org.assertj:assertj-core", "3.27.3", "version-update:semver-patch")])
        )
        res = mod.evaluate_dependabot_pr(make_gate(), SHA_OK, make_pr(), [commit], [])
        self.assertEqual(res.decision, "skip")
        self.assertIn("Routine dependency update", res.reason)

    def test_routine_update_with_unrelated_open_alert_skips(self) -> None:
        commit = make_commit(
            make_dependabot_message([("org.assertj:assertj-core", "3.27.3", "version-update:semver-patch")])
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="4.1.118.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "skip")
        self.assertEqual(res.matched_alerts, [])

    def test_vulnerability_fix_patch_approves_and_merges(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="4.1.118.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(coverage_percent=85.2), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "approve_and_merge")
        self.assertEqual(res.pr_number, 42)
        self.assertEqual(res.coverage_percent, 85.2)
        self.assertEqual(len(res.matched_alerts), 1)
        self.assertEqual(res.matched_alerts[0].advisory_label(), "GHSA-aaaa-bbbb-cccc (CVE-2026-12345)")

    def test_vulnerability_fix_minor_approves_and_merges(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.2.0.Final", "version-update:semver-minor")])
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="4.1.118.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(coverage_percent=85.2), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "approve_and_merge")

    def test_vulnerability_fix_below_first_patched_version_skips(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.117.Final", "version-update:semver-patch")])
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="4.1.118.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "skip")

    def test_vulnerability_fix_prerelease_below_patched_release_skips(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118-rc.1", "version-update:semver-patch")])
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="4.1.118.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "skip")

    def test_vulnerability_fix_semver_major_labels_manual_review(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "5.0.0.Final", "version-update:semver-major")])
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="5.0.0.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(coverage_percent=88.5), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "label_major_review")
        self.assertEqual(len(res.major_updates), 1)
        self.assertEqual(res.major_updates[0].name, "io.netty:netty-handler")
        self.assertEqual(len(res.matched_alerts), 1)

    def test_coverage_boundary_exact_80_skips_even_if_passed_flag_true(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        alerts = [make_alert()]
        # Exact 80.0% is NOT strictly > 80.0%
        res_false = mod.evaluate_dependabot_pr(
            make_gate(coverage_percent=80.0, passed=False), SHA_OK, make_pr(), [commit], alerts
        )
        self.assertEqual(res_false.decision, "skip")

        res_tampered_passed = mod.evaluate_dependabot_pr(
            make_gate(coverage_percent=80.0, passed=True), SHA_OK, make_pr(), [commit], alerts
        )
        self.assertEqual(res_tampered_passed.decision, "skip")

    def test_coverage_below_80_skips(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        alerts = [make_alert()]
        res = mod.evaluate_dependabot_pr(
            make_gate(coverage_percent=79.9, passed=False), SHA_OK, make_pr(), [commit], alerts
        )
        self.assertEqual(res.decision, "skip")

    def test_coverage_just_above_80_passes(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        alerts = [make_alert()]
        res = mod.evaluate_dependabot_pr(
            make_gate(coverage_percent=80.01, passed=True), SHA_OK, make_pr(), [commit], alerts
        )
        self.assertEqual(res.decision, "approve_and_merge")

    def test_live_pr_sha_mismatch_fails(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        res = mod.evaluate_dependabot_pr(
            make_gate(head_sha=SHA_OK),
            SHA_OK,
            make_pr(head_sha=SHA_OTHER),
            [commit],
            [make_alert()],
        )
        self.assertEqual(res.decision, "fail")
        self.assertIn("head SHA", res.reason)

    def test_coverage_gate_sha_mismatch_fails(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        res = mod.evaluate_dependabot_pr(
            make_gate(head_sha=SHA_OTHER),
            SHA_OK,
            make_pr(head_sha=SHA_OK),
            [commit],
            [make_alert()],
        )
        self.assertEqual(res.decision, "fail")

    def test_wrong_pr_author_fails(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        res = mod.evaluate_dependabot_pr(
            make_gate(),
            SHA_OK,
            make_pr(author="external-contributor"),
            [commit],
            [make_alert()],
        )
        self.assertEqual(res.decision, "fail")
        self.assertIn("author", res.reason)

    def test_non_dependabot_commit_fails(self) -> None:
        dep_commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        human_commit = make_commit(
            "sneaky commit",
            sha="deadbeef",
            author_login="mallory",
            committer_login="mallory",
            author_email="mallory@example.com",
            committer_email="mallory@example.com",
        )
        res = mod.evaluate_dependabot_pr(
            make_gate(),
            SHA_OK,
            make_pr(),
            [dep_commit, human_commit],
            [make_alert()],
        )
        self.assertEqual(res.decision, "fail")
        self.assertIn("deadbeef", res.reason)

    def test_spoofed_email_without_dependabot_login_fails(self) -> None:
        spoofed_commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")]),
            author_login=None,
            committer_login="mallory",
            author_email="49699333+dependabot[bot]@users.noreply.github.com",
        )
        res = mod.evaluate_dependabot_pr(
            make_gate(),
            SHA_OK,
            make_pr(),
            [spoofed_commit],
            [make_alert()],
        )
        self.assertEqual(res.decision, "fail")

    def test_grouped_pr_with_one_alert_fix_approves_and_merges(self) -> None:
        commit = make_commit(
            make_dependabot_message(
                [
                    ("org.assertj:assertj-core", "3.27.3", "version-update:semver-patch"),
                    ("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch"),
                    ("org.slf4j:slf4j-api", "2.0.17", "version-update:semver-minor"),
                ]
            )
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="4.1.118.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(coverage_percent=91.4), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "approve_and_merge")
        self.assertEqual(len(res.matched_alerts), 1)
        self.assertEqual(res.matched_alerts[0].dependency_name, "io.netty:netty-handler")

    def test_grouped_pr_with_alert_fix_and_unrelated_major_labels_manual_review(self) -> None:
        commit = make_commit(
            make_dependabot_message(
                [
                    ("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch"),
                    ("org.example:breaking-lib", "3.0.0", "version-update:semver-major"),
                ]
            )
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="4.1.118.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(coverage_percent=91.4), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "label_major_review")
        self.assertEqual([d.name for d in res.major_updates], ["org.example:breaking-lib"])

    def test_closed_pr_skips(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        res = mod.evaluate_dependabot_pr(
            make_gate(), SHA_OK, make_pr(state="closed"), [commit], [make_alert()]
        )
        self.assertEqual(res.decision, "skip")

    def test_alert_without_first_patched_version_matches_by_package_name(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched=None)]
        res = mod.evaluate_dependabot_pr(make_gate(), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "approve_and_merge")

    def test_case_insensitive_package_fallback(self) -> None:
        commit = make_commit(
            make_dependabot_message([("IO.Netty:Netty-Handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        alerts = [make_alert(package_name="io.netty:netty-handler", first_patched="4.1.118.Final")]
        res = mod.evaluate_dependabot_pr(make_gate(), SHA_OK, make_pr(), [commit], alerts)
        self.assertEqual(res.decision, "approve_and_merge")


class MainCliTests(unittest.TestCase):
    def test_cli_writes_github_output_on_approve_and_merge(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        with tempfile.TemporaryDirectory() as tmp:
            gate_file = Path(tmp) / "coverage-gate.json"
            out_file = Path(tmp) / "github_output.txt"
            gate_file.write_text(json.dumps(make_gate(coverage_percent=86.4)), encoding="utf-8")

            def fake_api(endpoint: str, paginate: bool = False):
                if endpoint == "repos/org/repo/pulls/42":
                    return make_pr()
                if endpoint.startswith("repos/org/repo/pulls/42/commits"):
                    return [commit]
                if endpoint.startswith("repos/org/repo/dependabot/alerts"):
                    return [make_alert()]
                raise AssertionError(f"Unexpected endpoint: {endpoint}")

            with mock.patch.object(mod, "_gh_api_json", side_effect=fake_api):
                rc = mod.main(
                    [
                        "--coverage-gate",
                        str(gate_file),
                        "--repo",
                        "org/repo",
                        "--expected-sha",
                        SHA_OK,
                        "--github-output",
                        str(out_file),
                    ]
                )

            self.assertEqual(rc, 0)
            outputs = dict(
                line.split("=", 1) for line in out_file.read_text(encoding="utf-8").splitlines() if "=" in line
            )
            self.assertEqual(outputs["decision"], "approve_and_merge")
            self.assertEqual(outputs["pr_number"], "42")
            self.assertEqual(outputs["coverage_percent"], "86.4")
            self.assertIn("GHSA-aaaa-bbbb-cccc", outputs["matched_advisories"])
            self.assertIn("CVE-2026-12345", outputs["matched_advisories"])

    def test_cli_returns_nonzero_on_integrity_failure(self) -> None:
        commit = make_commit(
            make_dependabot_message([("io.netty:netty-handler", "4.1.118.Final", "version-update:semver-patch")])
        )
        with tempfile.TemporaryDirectory() as tmp:
            gate_file = Path(tmp) / "coverage-gate.json"
            out_file = Path(tmp) / "github_output.txt"
            gate_file.write_text(json.dumps(make_gate()), encoding="utf-8")

            def fake_api(endpoint: str, paginate: bool = False):
                if endpoint == "repos/org/repo/pulls/42":
                    return make_pr(head_sha=SHA_OTHER)
                if endpoint.startswith("repos/org/repo/pulls/42/commits"):
                    return [commit]
                raise AssertionError(f"Alerts should not be fetched on integrity failure: {endpoint}")

            with mock.patch.object(mod, "_gh_api_json", side_effect=fake_api):
                rc = mod.main(
                    [
                        "--coverage-gate",
                        str(gate_file),
                        "--repo",
                        "org/repo",
                        "--expected-sha",
                        SHA_OK,
                        "--github-output",
                        str(out_file),
                    ]
                )

            self.assertEqual(rc, 1)
            outputs = dict(
                line.split("=", 1) for line in out_file.read_text(encoding="utf-8").splitlines() if "=" in line
            )
            self.assertEqual(outputs["decision"], "fail")


if __name__ == "__main__":
    unittest.main()
