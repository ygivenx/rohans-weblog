import os
from datetime import timezone as dt_timezone

from blog.intake import normalize_structured_payload
from django.utils import timezone
from research import github_editorial as editorial
from research import github_stars
from research.github_trending import TRENDING, submit_trending
from research.runs import record_findings, tracked


@tracked(TRENDING)
def run_github_roundup_pipeline(
    *,
    since_days=7,
    max_items=10,
    min_stars=0,
    min_signal=0.60,
    use_jev=True,
    use_llm=True,
    model=None,
    digest_date=None,
    dry_run=False,
    token=None,
    require_token=False,
    watchlist=None,
    use_watchlist=True,
):
    """
    End-to-end GitHub discovery (search, Trending pages, newsletters, HackerStack, watchlist) ->
    stars gained in the window -> bounded enrichment ->
    published project history -> replacement enrichment and ranking ->
    optional Jev triage -> OpenAI or validated deterministic
    synthesis -> contract validation -> submit_digest().
    """
    from blog import github_roundup as github
    from blog.morning_digest import next_edition_number

    ref_date = github.validate_pipeline_options(
        since_days=since_days,
        max_items=max_items,
        min_stars=min_stars,
        min_signal=min_signal,
        digest_date=digest_date,
    )
    date_str = ref_date.isoformat()
    _, window_end = github._edition_window_bounds(ref_date, since_days=since_days)

    resolved_token = (
        token if token is not None else os.environ.get("GITHUB_TOKEN", "")
    ).strip()
    if require_token and not resolved_token:
        raise github.GitHubRoundupError(
            "GITHUB_TOKEN is required when --require-token is enabled"
        )

    budget = github.GitHubApiBudget(is_authenticated=bool(resolved_token))
    warnings = []

    today_utc = timezone.now().astimezone(dt_timezone.utc).date()
    backdated_note = ""
    if ref_date < today_utc:
        backdated_note = (
            f"Note: metrics reflect repository state collected on {today_utc.isoformat()}, "
            f"not a historical snapshot as of {date_str}."
        )
        warnings.append(backdated_note)

    # 1. Discovery: bounded search queries + established-project watchlist release lane
    discovered = github.discover_repositories(
        ref_date=ref_date,
        queries=github.build_search_queries(
            ref_date, since_days=since_days, min_stars=min_stars
        ),
        since_days=since_days,
        min_stars=min_stars,
        token=resolved_token or None,
        budget=budget,
        warnings=warnings,
    )
    watchlist_hits = []
    if use_watchlist:
        watchlist_hits = github.discover_watchlist_releases(
            ref_date=ref_date,
            since_days=since_days,
            watchlist=watchlist,
            token=resolved_token or None,
            budget=budget,
            warnings=warnings,
        )

    by_key = {c.canonical_key: c for c in discovered}
    for wc in watchlist_hits:
        key = wc.canonical_key
        if key in by_key:
            existing = by_key[key]
            existing.is_watchlist = True
            existing.discovery_reason = "watchlist_release"
            existing.latest_release_id = wc.latest_release_id
            existing.latest_release_tag = wc.latest_release_tag
            existing.latest_release_name = wc.latest_release_name
            existing.latest_release_url = wc.latest_release_url
            existing.latest_release_published_at = wc.latest_release_published_at
            existing.latest_release_body = wc.latest_release_body
            existing.latest_release_is_prerelease = False
            existing.release_fetch_status = "ok"
            existing.event_url = wc.event_url
            existing.event_id = wc.event_id
            existing.event_tag = wc.event_tag
            existing.event_timestamp = wc.event_timestamp
        else:
            by_key[key] = wc
    discovered = list(by_key.values())

    if not discovered:
        return {
            "status": "empty",
            "date": date_str,
            "scanned": 0,
            "selected": 0,
            "warnings": warnings,
            "api_budget": budget.snapshot(),
        }

    # 2. Rank by stars gained, cross-referenced with newsletters and HackerStack
    discovered, star_sources = github_stars.gather(
        discovered,
        ref_date=ref_date,
        since_days=since_days,
        token=resolved_token or None,
        budget=budget,
        warnings=warnings,
    )
    github.score_repository_signals(
        discovered, ref_date=ref_date, since_days=since_days
    )

    enrich_cap = min(
        len(discovered),
        budget.enrichment_capacity(),
        (
            max(int(max_items) * 2 + 4, 16)
            if budget.is_authenticated
            else max(int(max_items) + 4, 12)
        ),
    )
    ordered = editorial.order_for_enrichment(discovered)
    # Prioritize AI candidates, leaving room for signals found in the README.
    ordered.sort(key=lambda r: r.ai_relevance_score < github.AI_RELEVANCE_MIN)
    enrichment_pool = ordered[:enrich_cap]
    dispatched_enrichment_keys = set()
    if enrichment_pool:
        github.enrich_repositories(
            enrichment_pool,
            token=resolved_token or None,
            budget=budget,
            window_end=window_end,
            warnings=warnings,
        )
        dispatched_enrichment_keys.update(r.canonical_key for r in enrichment_pool)

    # 3. Re-score AND re-sort after enrichment (fixes stale pre-enrichment ordering!)
    github.score_repository_signals(
        discovered, ref_date=ref_date, since_days=since_days
    )
    # Preserve discovery order on ties for the replacement fetches too.
    discovered.sort(key=lambda r: (bool(r.exclusion_reason), -r.deterministic_score))

    # Check all prior published coverage for a genuine new release.
    fresh_candidates, memory_skipped = github.filter_recently_featured(
        discovered,
        lookback_days=github.MEMORY_LOOKBACK_DAYS,
        ref_date=ref_date,
        since_days=since_days,
        exclude_date=ref_date,
    )
    if not fresh_candidates:
        return {
            "status": "filtered_all",
            "reason": "memory_dedupe",
            "date": date_str,
            "scanned": len(discovered),
            "memory_skipped": memory_skipped,
            "selected": 0,
            "warnings": warnings,
            "api_budget": budget.snapshot(),
        }

    # 5. Enrich any eligible replacements exposed by memory filtering, then re-score & re-sort
    triage_cap = max(int(max_items) * 2 + 4, 18)
    eligible_fresh = [r for r in fresh_candidates if not r.exclusion_reason]
    eligible_fresh.sort(key=lambda r: r.ai_relevance_score < github.AI_RELEVANCE_MIN)
    replacements_to_enrich = [
        r
        for r in eligible_fresh[:triage_cap]
        if r.canonical_key not in dispatched_enrichment_keys
    ]
    replacements_to_enrich = replacements_to_enrich[: budget.enrichment_capacity()]
    if replacements_to_enrich and not budget.is_rate_limited("core"):
        github.enrich_repositories(
            replacements_to_enrich,
            token=resolved_token or None,
            budget=budget,
            window_end=window_end,
            warnings=warnings,
        )
        dispatched_enrichment_keys.update(
            r.canonical_key for r in replacements_to_enrich
        )

    # Enforce minimum enrichment: require completed enrichment and a non-failed root listing
    enriched_candidates = []
    for r in fresh_candidates:
        if r.canonical_key not in dispatched_enrichment_keys:
            continue
        if not r.enriched or r.root_fetch_status == "failed":
            continue
        enriched_candidates.append(r)

    # Final deterministic re-score & re-sort before triage
    github.score_repository_signals(
        enriched_candidates, ref_date=ref_date, since_days=since_days
    )
    enriched_candidates.sort(
        key=lambda r: (
            bool(r.exclusion_reason),
            -r.deterministic_score,
            r.canonical_key,
        )
    )
    triage_pool = [
        r
        for r in enriched_candidates
        if not r.exclusion_reason and r.ai_relevance_score >= github.AI_RELEVANCE_MIN
    ][:triage_cap]

    if not triage_pool:
        return {
            "status": "filtered_all",
            "reason": "substance_or_relevance",
            "date": date_str,
            "scanned": len(discovered),
            "memory_skipped": memory_skipped,
            "selected": 0,
            "warnings": warnings,
            "api_budget": budget.snapshot(),
        }

    # 6. Optional Jev ("System One") triage
    jev_key = os.environ.get("JEV_API_KEY", "").strip()
    jev_used = False
    jev_called = 0
    jev_failed = 0
    if use_jev and jev_key:
        jev_used = True
        for repo in triage_pool:
            try:
                github.score_repo_with_jev(repo, jev_key)
                jev_called += 1
            except github.GitHubRoundupError as exc:
                jev_failed += 1
                github.logger.warning(
                    "Jev scoring failed for %s: %s", repo.full_name, exc
                )
        if jev_failed:
            warnings.append(f"Jev triage failed for {jev_failed} candidate(s)")

    selected, runner_ups = github.select_repos_with_runner_ups(
        triage_pool,
        min_signal=min_signal,
        jev_used=jev_used,
        max_items=max_items,
    )
    if (
        budget.is_authenticated
        and len(selected) < max_items
        and budget.is_rate_limited("core")
    ):
        # Editions publish on their own, so fail and let the scheduler retry.
        raise github.GitHubRoundupError(
            f"GitHub's request limit left only {len(selected)} of {max_items} projects"
        )
    selected_keys = {repo.canonical_key for repo in selected}
    record_findings(
        {
            "kind": "github",
            "identifier": repo.full_name.lower(),
            "url": repo.html_url,
            "title": repo.full_name,
            "score": repo.score,
            "selected": repo.canonical_key in selected_keys,
            "evidence": {
                "stars": repo.stars,
                "stars_gained": repo.stars_gained,
                "newsletters": repo.newsletter_mentions,
                "release": repo.latest_release_tag,
                "forks": repo.forks,
                "created_at": repo.created_at,
                "pushed_at": repo.pushed_at,
                "event_url": repo.event_url,
                "event_id": repo.event_id,
                "event_timestamp": repo.event_timestamp,
                "release_url": repo.latest_release_url,
                "release_date": repo.latest_release_published_at,
                "discussions": repo.hackerstack_discussions,
                "substance": repo.substance_kind,
                "returning": repo.major_release_return,
                "description": repo.description,
                "reason": repo.discovery_reason,
                "topic": repo.section,
                "role": repo.slot,
                "weekly_event": repo.weekly_event,
                "weekly_date": repo.weekly_date,
                "jev_model": github.JEV_MODEL if repo.jev_scored else "",
                "signal": repo.p_signal,
                "novelty": repo.p_novelty,
                "corroboration": repo.hackerstack_corroboration,
            },
        }
        for repo in triage_pool
    )
    if not selected:
        return {
            "status": "filtered_all",
            "reason": "min_signal",
            "date": date_str,
            "scanned": len(discovered),
            "memory_skipped": memory_skipped,
            "jev_used": jev_used,
            "jev_called": jev_called,
            "jev_failed": jev_failed,
            "selected": 0,
            "warnings": warnings,
            "api_budget": budget.snapshot(),
        }

    tickers, ticker_label = github.build_github_tickers(
        selected,
        total_scanned=len(discovered),
        ref_date=ref_date,
        since_days=since_days,
    )

    # 7. Synthesis with validated deterministic fallback on malformed LLM output
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    llm_used = False
    fallback_mode = False
    fallback_reason = ""
    chosen_model = (
        model or os.environ.get("OPENAI_DIGEST_MODEL", github.DEFAULT_OPENAI_MODEL)
    ).strip()

    if use_llm and openai_key:
        try:
            synthesized = github.synthesize_github_with_openai(
                selected,
                date_str,
                since_days=since_days,
                api_key=openai_key,
                model=chosen_model,
                backdated_note=backdated_note,
            )
            llm_used = True
        except github.GitHubRoundupError as exc:
            fallback_mode = True
            fallback_reason = str(exc)
            warnings.append(
                f"OpenAI synthesis degraded to deterministic fallback: {exc}"
            )
            github.logger.warning(
                "OpenAI synthesis failed; falling back to deterministic builder: %s",
                exc,
            )
            synthesized = github.build_deterministic_payload(
                selected,
                digest_date=date_str,
                total_scanned=len(discovered),
                since_days=since_days,
                backdated_note=backdated_note,
            )
    else:
        fallback_mode = True
        fallback_reason = "no_llm_flag" if not use_llm else "missing_openai_api_key"
        synthesized = github.build_deterministic_payload(
            selected,
            digest_date=date_str,
            total_scanned=len(discovered),
            since_days=since_days,
            backdated_note=backdated_note,
        )

    also_in_inbox = (
        github._build_also_trending_rows(runner_ups)
        if not any(r.slot == editorial.RADAR for r in selected)
        else []
    )
    synthesized["also_in_inbox"] = also_in_inbox
    repo_url_map = {r.canonical_key: github.allowed_urls_for_repo(r) for r in selected}
    github.enforce_grounded_github_urls(
        synthesized,
        github.allowed_urls_for_repos([*selected, *runner_ups]),
        repo_url_map=repo_url_map,
    )
    also_in_inbox = synthesized.pop("also_in_inbox", also_in_inbox)

    sections_payload = list(synthesized.get("sections") or [])
    through_line = (synthesized.get("through_line") or "").strip()
    edition_headline = (synthesized.get("title") or "").strip()
    edition_number = next_edition_number(TRENDING, ref_date)

    enrichment_stats = {
        "release_ok": sum(1 for r in selected if r.release_fetch_status == "ok"),
        "release_not_found": sum(
            1 for r in selected if r.release_fetch_status == "not_found"
        ),
        "release_failed": sum(
            1 for r in selected if r.release_fetch_status == "failed"
        ),
        "readme_ok": sum(1 for r in selected if r.readme_fetch_status == "ok"),
        "readme_failed": sum(1 for r in selected if r.readme_fetch_status == "failed"),
        "root_ok": sum(1 for r in selected if r.root_fetch_status == "ok"),
        "root_failed": sum(1 for r in selected if r.root_fetch_status == "failed"),
    }
    meta_payload = {
        "triaged_count": len(discovered),
        "triaged_label": "repos scanned",
        "selected_count": len(selected),
        "watchlist_hits": len(watchlist_hits),
        "star_sources": star_sources,
        "memory_skipped": memory_skipped,
        "since_days": since_days,
        "model": chosen_model if llm_used else "deterministic",
        "fallback_mode": fallback_mode,
        "fallback_reason": fallback_reason,
        "warnings": warnings,
        "enrichment_stats": enrichment_stats,
        "api_budget": budget.snapshot(),
        "featured_repos": [
            {
                "full_name": r.full_name,
                "release_tag": r.latest_release_tag,
                "event_id": r.event_id or r.latest_release_id,
                "discovery_reason": r.discovery_reason,
                "topic": r.section,
                "role": r.slot,
                "weekly_event": r.weekly_event,
                "weekly_date": r.weekly_date,
            }
            for r in selected
        ],
    }

    # Validate final payload contract identically for BOTH dry-run and DB submission (P0.3)
    normalized_preview = normalize_structured_payload(
        sections_payload,
        edition_headline=edition_headline,
        edition_number=edition_number,
        lede=synthesized.get("lede", ""),
        tickers=tickers,
        ticker_label=ticker_label,
        top_stories=synthesized.get("top_stories") or [],
        through_line=through_line,
        also_in_inbox=also_in_inbox,
        also_eyebrow="Early signals",
        also_heading=editorial.RADAR,
        also_cta="Repo",
        meta=meta_payload,
    )

    summary = {
        "status": "dry_run" if dry_run else "submitted",
        "series": TRENDING,
        "date": date_str,
        "edition_number": edition_number,
        "edition_headline": edition_headline,
        "scanned": len(discovered),
        "watchlist_hits": len(watchlist_hits),
        "star_sources": star_sources,
        "candidates": len(fresh_candidates),
        "memory_skipped": memory_skipped,
        "selected": len(selected),
        "runner_ups": len(runner_ups),
        "tickers": tickers,
        "ticker_label": ticker_label,
        "jev_model": github.JEV_MODEL if jev_called else "",
        "jev_used": jev_used,
        "jev_called": jev_called,
        "jev_failed": jev_failed,
        "llm_used": llm_used,
        "fallback_mode": fallback_mode,
        "fallback_reason": fallback_reason,
        "model": chosen_model if llm_used else "deterministic",
        "warnings": warnings,
        "enrichment_stats": enrichment_stats,
        "api_budget": budget.snapshot(),
        "selected_repos": [
            {
                "full_name": r.full_name,
                "section": github.GITHUB_SECTION_LABELS.get(r.section, r.section),
                "discovery_reason": r.discovery_reason,
                "topic": r.section,
                "role": r.slot,
                "weekly_event": r.weekly_event,
                "weekly_date": r.weekly_date,
                "stars": r.stars,
                "stars_gained": r.stars_gained,
                "newsletters": r.newsletter_mentions,
                "discussions": len(editorial.in_week_discussions(r)),
                "language": r.language,
                "license": r.license_spdx,
                "license_class": r.license_class,
                "release_tag": r.latest_release_tag,
                "substance_kind": r.substance_kind,
                "depth": r.depth,
                "is_lead": r.is_lead,
                "p_signal": round(r.p_signal, 2),
                "p_novelty": round(r.p_novelty, 2),
                "score": round(r.score, 3),
            }
            for r in selected
        ],
        "payload": synthesized,
        "normalized_payload": normalized_preview,
    }
    if dry_run:
        return summary

    github.ensure_github_series()
    digest, created = submit_trending(
        day=ref_date,
        number=edition_number,
        edition_headline=edition_headline,
        lede=synthesized.get("lede", ""),
        tickers=tickers,
        ticker_label=ticker_label,
        top_stories=synthesized.get("top_stories") or [],
        tags=synthesized.get("tags") or [],
        sections=sections_payload,
        through_line=through_line,
        also_in_inbox=also_in_inbox,
        also_eyebrow="Early signals",
        also_heading=editorial.RADAR,
        also_cta="Repo",
        meta=meta_payload,
        source="api",
    )

    summary["revision_id"] = digest.submitted_revision.pk
    summary["revision_state"] = digest.submitted_revision.state
    summary["digest_id"] = digest.pk
    summary["digest_status"] = digest.status
    summary["created"] = created
    return summary
