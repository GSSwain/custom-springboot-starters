#!/usr/bin/env python3
"""Evaluate a Dependabot PR for automated security-fix approval and merge.

Uses Python 3 standard library only (zero third-party dependencies).
Exits 0 with decision in {approve_and_merge, label_major_review, skip},
or exits 1 (decision=fail) on integrity / anti-TOCTOU / API errors.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

DEPENDABOT_LOGIN = "dependabot[bot]"
COVERAGE_THRESHOLD = 80.0
MAJOR_UPDATE_TYPE = "version-update:semver-major"

DEPENDABOT_AUTHOR_EMAILS = frozenset(
    {
        "49699333+dependabot[bot]@users.noreply.github.com",
        "dependabot[bot]@users.noreply.github.com",
        "support@github.com",
    }
)
ALLOWED_COMMITTER_LOGINS = frozenset({DEPENDABOT_LOGIN, "web-flow"})
ALLOWED_COMMITTER_EMAILS = frozenset(
    {
        "49699333+dependabot[bot]@users.noreply.github.com",
        "dependabot[bot]@users.noreply.github.com",
        "noreply@github.com",
        "support@github.com",
    }
)

# Maven/SemVer-aware qualifier ordering: pre-releases < release < post-release.
RELEASE_QUALIFIERS = frozenset({"final", "ga", "release"})
QUALIFIER_RANKS: dict[str, int] = {
    "snapshot": 0,
    "alpha": 1,
    "a": 1,
    "beta": 2,
    "b": 2,
    "milestone": 3,
    "m": 3,
    "rc": 4,
    "cr": 4,
    # 5 is reserved for a final release (no qualifier or final/ga/release)
    "sp": 6,
    "patch": 6,
    "sec": 6,
}
RELEASE_RANK = 5

_LEADING_V_RE = re.compile(r"^[vV](?=\d)")
_CORE_PREFIX_RE = re.compile(r"^(\d+(?:\.\d+)*)(.*)$")
_TOKEN_RE = re.compile(r"(\d+|[A-Za-z]+)")
_YAML_LIST_KV_RE = re.compile(r"^\s*-\s+([A-Za-z0-9_-]+)\s*:\s*(.*)$")
_YAML_LIST_EMPTY_RE = re.compile(r"^\s*-\s*$")
_YAML_INDENTED_KV_RE = re.compile(r"^(\s+)([A-Za-z0-9_-]+)\s*:\s*(.*)$")


@dataclasses.dataclass(frozen=True)
class UpdatedDependency:
    name: str
    version: str
    update_type: str
    dependency_type: str = ""
    dependency_group: str = ""

    def label(self) -> str:
        return f"{self.name}@{self.version}" if self.version else self.name


@dataclasses.dataclass(frozen=True)
class MatchedAlert:
    alert_number: int | None
    package_name: str
    dependency_name: str
    dependency_version: str
    first_patched_version: str | None
    ghsa_id: str | None
    cve_id: str | None
    severity: str | None

    def advisory_label(self) -> str:
        if self.ghsa_id and self.cve_id:
            return f"{self.ghsa_id} ({self.cve_id})"
        if self.ghsa_id:
            return self.ghsa_id
        if self.cve_id:
            return self.cve_id
        if self.alert_number is not None:
            return f"alert#{self.alert_number}"
        return self.package_name


@dataclasses.dataclass
class EvaluationResult:
    decision: str  # approve_and_merge | label_major_review | skip | fail
    reason: str
    pr_number: int | None = None
    coverage_percent: float | None = None
    matched_alerts: list[MatchedAlert] = dataclasses.field(default_factory=list)
    updated_dependencies: list[UpdatedDependency] = dataclasses.field(default_factory=list)
    major_updates: list[UpdatedDependency] = dataclasses.field(default_factory=list)


def _strip_quotes(value: str) -> str:
    val = value.strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]
    return val


def parse_dependabot_metadata(commit_messages: list[str]) -> list[UpdatedDependency]:
    """Extract all updated-dependencies entries from Dependabot YAML commit trailers."""
    results: list[UpdatedDependency] = []
    seen: set[tuple[str, str, str]] = set()

    for message in commit_messages:
        if not message:
            continue
        lines = message.splitlines()

        # Collect candidate YAML blocks delimited by --- ... (or --- to EOF).
        blocks: list[list[str]] = []
        current_block: list[str] | None = None
        for line in lines:
            stripped = line.strip()
            if stripped == "---":
                if current_block is not None:
                    blocks.append(current_block)
                current_block = []
            elif stripped == "..." and current_block is not None:
                blocks.append(current_block)
                current_block = None
            elif current_block is not None:
                current_block.append(line)
        if current_block is not None:
            blocks.append(current_block)

        for block in blocks:
            idx = 0
            while idx < len(block):
                if block[idx].strip() == "updated-dependencies:":
                    idx += 1
                    current_item: dict[str, str] | None = None
                    while idx < len(block):
                        raw = block[idx]
                        if not raw.strip():
                            idx += 1
                            continue

                        list_kv = _YAML_LIST_KV_RE.match(raw)
                        if list_kv:
                            if current_item:
                                _append_dependency(current_item, results, seen)
                            current_item = {list_kv.group(1): _strip_quotes(list_kv.group(2))}
                            idx += 1
                            continue

                        if _YAML_LIST_EMPTY_RE.match(raw):
                            if current_item:
                                _append_dependency(current_item, results, seen)
                            current_item = {}
                            idx += 1
                            continue

                        indented_kv = _YAML_INDENTED_KV_RE.match(raw)
                        if indented_kv and current_item is not None:
                            current_item[indented_kv.group(2)] = _strip_quotes(indented_kv.group(3))
                            idx += 1
                            continue

                        # Top-level key (no leading indent) ends updated-dependencies list.
                        break

                    if current_item:
                        _append_dependency(current_item, results, seen)
                else:
                    idx += 1

    return results


def _append_dependency(
    item: dict[str, str],
    results: list[UpdatedDependency],
    seen: set[tuple[str, str, str]],
) -> None:
    name = item.get("dependency-name", "").strip()
    if not name:
        return
    version = item.get("dependency-version", "").strip()
    update_type = item.get("update-type", "").strip()
    key = (name, version, update_type)
    if key in seen:
        return
    seen.add(key)
    results.append(
        UpdatedDependency(
            name=name,
            version=version,
            update_type=update_type,
            dependency_type=item.get("dependency-type", "").strip(),
            dependency_group=item.get("dependency-group", "").strip(),
        )
    )


def _parse_version(version: str) -> tuple[list[int], list[int | str]]:
    """Parse a version string into (numeric_core, normalized_qualifier_tokens)."""
    cleaned = version.strip()
    cleaned = _LEADING_V_RE.sub("", cleaned)
    # Strip SemVer build metadata (+...)
    if "+" in cleaned:
        cleaned = cleaned.split("+", 1)[0]

    core: list[int] = []
    rest = cleaned
    m = _CORE_PREFIX_RE.match(cleaned)
    if m:
        core = [int(part) for part in m.group(1).split(".")]
        rest = m.group(2)

    raw_tokens = _TOKEN_RE.findall(rest)
    tokens: list[int | str] = []
    for tok in raw_tokens:
        if tok.isdigit():
            tokens.append(int(tok))
        else:
            lowered = tok.lower()
            if lowered in RELEASE_QUALIFIERS and not tokens:
                # Leading release-equivalent qualifier like .Final / .RELEASE / .GA
                continue
            tokens.append(lowered)

    # Drop trailing release-equivalent qualifiers (e.g. if only release markers existed)
    while tokens and isinstance(tokens[-1], str) and tokens[-1] in RELEASE_QUALIFIERS:
        tokens.pop()

    return core, tokens


def _qualifier_rank(tokens: list[int | str]) -> int:
    if not tokens:
        return RELEASE_RANK
    first = tokens[0]
    if isinstance(first, str) and first in QUALIFIER_RANKS:
        return QUALIFIER_RANKS[first]
    # Unknown non-numeric qualifier (e.g. -jre, -android, -redhat) sorts right after release
    # unless compared against an identical qualifier prefix.
    return RELEASE_RANK if isinstance(first, int) else RELEASE_RANK - 1


def compare_versions(v1: str, v2: str) -> int:
    """Compare two version strings. Returns -1 if v1 < v2, 0 if equal, 1 if v1 > v2."""
    core1, qual1 = _parse_version(v1)
    core2, qual2 = _parse_version(v2)

    max_len = max(len(core1), len(core2))
    for i in range(max_len):
        n1 = core1[i] if i < len(core1) else 0
        n2 = core2[i] if i < len(core2) else 0
        if n1 != n2:
            return -1 if n1 < n2 else 1

    if qual1 == qual2:
        return 0

    rank1 = _qualifier_rank(qual1)
    rank2 = _qualifier_rank(qual2)
    if rank1 != rank2:
        return -1 if rank1 < rank2 else 1

    # Same rank (e.g. both rc or both unknown qualifiers): compare token-by-token
    for t1, t2 in zip(qual1, qual2):
        if t1 == t2:
            continue
        if isinstance(t1, int) and isinstance(t2, int):
            return -1 if t1 < t2 else 1
        if isinstance(t1, str) and isinstance(t2, str):
            r1 = QUALIFIER_RANKS.get(t1)
            r2 = QUALIFIER_RANKS.get(t2)
            if r1 is not None and r2 is not None and r1 != r2:
                return -1 if r1 < r2 else 1
            if t1 != t2:
                return -1 if t1 < t2 else 1
        # Int vs str mismatch: numeric token sorts after string token
        return 1 if isinstance(t1, int) else -1

    if len(qual1) != len(qual2):
        return -1 if len(qual1) < len(qual2) else 1

    return 0


def is_dependabot_commit(commit_obj: dict[str, Any]) -> bool:
    """Return True iff the GitHub PR commit object is genuinely authored by dependabot[bot]."""
    if not isinstance(commit_obj, dict):
        return False

    top_author = commit_obj.get("author")
    if not isinstance(top_author, dict) or top_author.get("login") != DEPENDABOT_LOGIN:
        return False

    top_committer = commit_obj.get("committer")
    if isinstance(top_committer, dict):
        committer_login = top_committer.get("login")
        if committer_login and committer_login not in ALLOWED_COMMITTER_LOGINS:
            return False

    git_commit = commit_obj.get("commit")
    if isinstance(git_commit, dict):
        git_author = git_commit.get("author")
        if isinstance(git_author, dict):
            author_email = (git_author.get("email") or "").strip().lower()
            if author_email and author_email not in DEPENDABOT_AUTHOR_EMAILS:
                return False

        git_committer = git_commit.get("committer")
        if isinstance(git_committer, dict):
            committer_email = (git_committer.get("email") or "").strip().lower()
            if committer_email and committer_email not in ALLOWED_COMMITTER_EMAILS:
                return False

    return True


def _extract_alert_package_name(alert: dict[str, Any]) -> str:
    dep = alert.get("dependency")
    if isinstance(dep, dict):
        pkg = dep.get("package")
        if isinstance(pkg, dict) and pkg.get("name"):
            return str(pkg["name"]).strip()
    vuln = alert.get("security_vulnerability")
    if isinstance(vuln, dict):
        pkg = vuln.get("package")
        if isinstance(pkg, dict) and pkg.get("name"):
            return str(pkg["name"]).strip()
    return ""


def _extract_first_patched_version(alert: dict[str, Any]) -> str | None:
    vuln = alert.get("security_vulnerability")
    if isinstance(vuln, dict):
        fpv = vuln.get("first_patched_version")
        if isinstance(fpv, dict):
            identifier = fpv.get("identifier")
            if isinstance(identifier, str) and identifier.strip():
                return identifier.strip()
    return None


def match_open_alerts(
    updated_deps: list[UpdatedDependency],
    alerts: list[dict[str, Any]],
) -> list[MatchedAlert]:
    """Match updated dependencies against open Dependabot vulnerability alerts."""
    matches: list[MatchedAlert] = []
    seen: set[tuple[int | None, str | None, str, str]] = set()

    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        state = str(alert.get("state", "open")).lower()
        if state != "open":
            continue

        alert_pkg = _extract_alert_package_name(alert)
        if not alert_pkg:
            continue

        patched_version = _extract_first_patched_version(alert)
        advisory = alert.get("security_advisory") if isinstance(alert.get("security_advisory"), dict) else {}
        ghsa_id = advisory.get("ghsa_id")
        cve_id = advisory.get("cve_id")
        severity = advisory.get("severity") or (
            alert.get("security_vulnerability", {}).get("severity")
            if isinstance(alert.get("security_vulnerability"), dict)
            else None
        )
        alert_number = alert.get("number") if isinstance(alert.get("number"), int) else None

        # Exact package name match primary, case-insensitive fallback
        candidate_deps = [d for d in updated_deps if d.name == alert_pkg]
        if not candidate_deps:
            alert_pkg_lower = alert_pkg.lower()
            candidate_deps = [d for d in updated_deps if d.name.lower() == alert_pkg_lower]

        for dep in candidate_deps:
            if patched_version is not None:
                if not dep.version:
                    continue
                if compare_versions(dep.version, patched_version) < 0:
                    continue

            dedupe_key = (alert_number, ghsa_id, dep.name, dep.version)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)

            matches.append(
                MatchedAlert(
                    alert_number=alert_number,
                    package_name=alert_pkg,
                    dependency_name=dep.name,
                    dependency_version=dep.version,
                    first_patched_version=patched_version,
                    ghsa_id=str(ghsa_id) if ghsa_id else None,
                    cve_id=str(cve_id) if cve_id else None,
                    severity=str(severity) if severity else None,
                )
            )

    return matches


def validate_coverage_gate_payload(
    coverage_gate: Any,
    expected_sha: str,
) -> tuple[int, float, bool] | EvaluationResult:
    """Validate structure & SHA integrity of coverage-gate.json."""
    if not isinstance(coverage_gate, dict):
        return EvaluationResult("fail", "coverage-gate.json must be a JSON object.")

    pr_number = coverage_gate.get("pr_number")
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number <= 0:
        return EvaluationResult("fail", f"Invalid pr_number in coverage-gate.json: {pr_number!r}")

    gate_sha = coverage_gate.get("head_sha")
    if not isinstance(gate_sha, str) or not gate_sha.strip():
        return EvaluationResult("fail", "Missing head_sha in coverage-gate.json.", pr_number=pr_number)

    if gate_sha != expected_sha:
        return EvaluationResult(
            "fail",
            f"Coverage gate head_sha ({gate_sha}) does not match expected workflow_run head_sha ({expected_sha}).",
            pr_number=pr_number,
        )

    passed = coverage_gate.get("passed")
    if not isinstance(passed, bool):
        return EvaluationResult(
            "fail",
            f"Invalid passed flag in coverage-gate.json: {passed!r}",
            pr_number=pr_number,
        )

    raw_cov = coverage_gate.get("coverage_percent")
    if isinstance(raw_cov, bool) or not isinstance(raw_cov, (int, float)):
        return EvaluationResult(
            "fail",
            f"Invalid coverage_percent in coverage-gate.json: {raw_cov!r}",
            pr_number=pr_number,
        )

    return pr_number, float(raw_cov), passed


def evaluate_dependabot_pr(
    coverage_gate: Any,
    expected_sha: str,
    pr_data: dict[str, Any],
    commits: list[dict[str, Any]],
    alerts: list[dict[str, Any]] | Callable[[], list[dict[str, Any]]],
) -> EvaluationResult:
    """Run all security, coverage, and vulnerability checks and return a decision."""
    gate_validation = validate_coverage_gate_payload(coverage_gate, expected_sha)
    if isinstance(gate_validation, EvaluationResult):
        return gate_validation
    pr_number, coverage_percent, passed = gate_validation

    # 2. Verify live PR integrity (anti-TOCTOU)
    if not isinstance(pr_data, dict):
        return EvaluationResult("fail", "Live PR payload is invalid.", pr_number=pr_number, coverage_percent=coverage_percent)

    pr_author = (pr_data.get("user") or {}).get("login") if isinstance(pr_data.get("user"), dict) else None
    if pr_author != DEPENDABOT_LOGIN:
        return EvaluationResult(
            "fail",
            f"Live PR #{pr_number} author is {pr_author!r}, expected {DEPENDABOT_LOGIN!r}.",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
        )

    live_sha = (pr_data.get("head") or {}).get("sha") if isinstance(pr_data.get("head"), dict) else None
    if live_sha != expected_sha:
        return EvaluationResult(
            "fail",
            f"Live PR #{pr_number} head SHA ({live_sha}) does not match verified CI head SHA ({expected_sha}).",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
        )

    if not isinstance(commits, list) or not commits:
        return EvaluationResult(
            "fail",
            f"Live PR #{pr_number} returned no commits; refusing auto-approval.",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
        )

    for idx, commit_obj in enumerate(commits):
        if not is_dependabot_commit(commit_obj):
            commit_sha = commit_obj.get("sha", f"index-{idx}") if isinstance(commit_obj, dict) else f"index-{idx}"
            return EvaluationResult(
                "fail",
                f"Commit {commit_sha} in PR #{pr_number} is not genuinely authored by {DEPENDABOT_LOGIN}.",
                pr_number=pr_number,
                coverage_percent=coverage_percent,
            )

    pr_state = pr_data.get("state")
    if pr_state != "open":
        return EvaluationResult(
            "skip",
            f"PR #{pr_number} is not open (state={pr_state!r}); skipping.",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
        )

    # 1b. Enforce strictly > 80.0% coverage gate
    if passed is not True or coverage_percent <= COVERAGE_THRESHOLD:
        return EvaluationResult(
            "skip",
            f"Coverage gate not met (coverage={coverage_percent}%, passed={passed}, required > {COVERAGE_THRESHOLD}%).",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
        )

    # 3. Parse Dependabot metadata from PR commit messages
    commit_messages = [
        str((c.get("commit") or {}).get("message") or "")
        for c in commits
        if isinstance(c, dict)
    ]
    updated_deps = parse_dependabot_metadata(commit_messages)
    if not updated_deps:
        return EvaluationResult(
            "skip",
            f"No Dependabot updated-dependencies metadata found in PR #{pr_number} commits; skipping.",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
        )

    # 4. Verify open Dependabot vulnerability alerts
    open_alerts = alerts() if callable(alerts) else alerts
    if not isinstance(open_alerts, list):
        return EvaluationResult(
            "fail",
            "Dependabot alerts payload is not a JSON list.",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
            updated_dependencies=updated_deps,
        )

    matched_alerts = match_open_alerts(updated_deps, open_alerts)
    if not matched_alerts:
        return EvaluationResult(
            "skip",
            f"Routine dependency update on PR #{pr_number}: no open Dependabot vulnerability alert matched with a satisfied patched version.",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
            updated_dependencies=updated_deps,
        )

    # 5. Semver-major safety check across all updated dependencies in the PR
    major_updates = [d for d in updated_deps if d.update_type == MAJOR_UPDATE_TYPE]
    advisory_summary = ", ".join(dict.fromkeys(m.advisory_label() for m in matched_alerts))
    if major_updates:
        major_summary = ", ".join(d.label() for d in major_updates)
        return EvaluationResult(
            "label_major_review",
            f"Matched open vulnerability alert(s) ({advisory_summary}) on PR #{pr_number}, "
            f"but PR includes semver-major update(s) ({major_summary}); labeling for manual review.",
            pr_number=pr_number,
            coverage_percent=coverage_percent,
            matched_alerts=matched_alerts,
            updated_dependencies=updated_deps,
            major_updates=major_updates,
        )

    return EvaluationResult(
        "approve_and_merge",
        f"Verified Dependabot security PR #{pr_number}: coverage {coverage_percent}% (> {COVERAGE_THRESHOLD}%) "
        f"and matched open alert(s) ({advisory_summary}).",
        pr_number=pr_number,
        coverage_percent=coverage_percent,
        matched_alerts=matched_alerts,
        updated_dependencies=updated_deps,
    )


def _gh_api_json(endpoint: str, paginate: bool = False) -> Any:
    cmd = ["gh", "api"]
    if paginate:
        cmd.extend(["--paginate", "--slurp"])
    cmd.append(endpoint)

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"gh api {endpoint!r} failed: {err}")

    data = json.loads(proc.stdout)
    if paginate and isinstance(data, list):
        flattened: list[Any] = []
        for page in data:
            if isinstance(page, list):
                flattened.extend(page)
            else:
                flattened.append(page)
        return flattened
    return data


def _sanitize_output(value: Any) -> str:
    return str(value).replace("\r", " ").replace("\n", " ").strip()


def _write_github_output(path: Path, result: EvaluationResult) -> None:
    advisories = ", ".join(dict.fromkeys(m.advisory_label() for m in result.matched_alerts))
    packages = ", ".join(dict.fromkeys(f"{m.dependency_name}@{m.dependency_version}" for m in result.matched_alerts))
    major_updates = ", ".join(d.label() for d in result.major_updates)

    lines = [
        f"decision={_sanitize_output(result.decision)}",
        f"pr_number={_sanitize_output(result.pr_number if result.pr_number is not None else '')}",
        f"coverage_percent={_sanitize_output(result.coverage_percent if result.coverage_percent is not None else '')}",
        f"matched_advisories={_sanitize_output(advisories)}",
        f"matched_packages={_sanitize_output(packages)}",
        f"major_updates={_sanitize_output(major_updates)}",
        f"reason={_sanitize_output(result.reason)}",
    ]
    with path.open("a", encoding="utf-8") as fh:
        for line in lines:
            fh.write(line + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate a Dependabot PR against coverage > 80%, live PR integrity, and open vulnerability alerts."
    )
    parser.add_argument("--coverage-gate", required=True, help="Path to coverage-gate.json artifact")
    parser.add_argument("--repo", required=True, help="GitHub repository (owner/name)")
    parser.add_argument("--expected-sha", required=True, help="Expected workflow_run head SHA")
    parser.add_argument("--github-output", default="", help="Optional GITHUB_OUTPUT file path")
    args = parser.parse_args(argv)

    gate_path = Path(args.coverage_gate)
    try:
        coverage_gate = json.loads(gate_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: Failed to read coverage gate file {gate_path}: {exc}", file=sys.stderr)
        return 1

    gate_validation = validate_coverage_gate_payload(coverage_gate, args.expected_sha)
    if isinstance(gate_validation, EvaluationResult):
        print(f"ERROR: {gate_validation.reason}", file=sys.stderr)
        if args.github_output:
            _write_github_output(Path(args.github_output), gate_validation)
        return 1

    pr_number, _, _ = gate_validation

    try:
        pr_data = _gh_api_json(f"repos/{args.repo}/pulls/{pr_number}", paginate=False)
        commits = _gh_api_json(f"repos/{args.repo}/pulls/{pr_number}/commits?per_page=100", paginate=True)
        result = evaluate_dependabot_pr(
            coverage_gate=coverage_gate,
            expected_sha=args.expected_sha,
            pr_data=pr_data,
            commits=commits,
            alerts=lambda: _gh_api_json(
                f"repos/{args.repo}/dependabot/alerts?state=open&per_page=100",
                paginate=True,
            ),
        )
    except (RuntimeError, json.JSONDecodeError) as exc:
        fail_result = EvaluationResult("fail", str(exc), pr_number=pr_number)
        print(f"ERROR: {fail_result.reason}", file=sys.stderr)
        if args.github_output:
            _write_github_output(Path(args.github_output), fail_result)
        return 1

    if args.github_output:
        _write_github_output(Path(args.github_output), result)

    stream = sys.stderr if result.decision == "fail" else sys.stdout
    print(f"decision={result.decision}: {result.reason}", file=stream)
    return 1 if result.decision == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
