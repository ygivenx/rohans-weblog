# Digest research and editorial review

Run `uv run python manage.py migrate` before starting the web process or scheduler. The existing morning digest and GitHub commands and Dagu schedules stay in place. Their orchestration lives in `research/pipelines/`. Domain helpers remain in `blog/`. Publishing owns composition, revision decisions and feed distribution.

## Trace an edition

1. Open **Research → Research runs** in Django admin. Each non-preview invocation records its outcome, timing, selected options and available usage metrics. A blank cost means the provider did not supply a price.
2. Search **Research findings** for the project name or citation ID. A source has a stable identity across runs. Each finding freezes the available evidence for that run. GitHub records the final candidate pool, including unselected projects. Selection alone does not establish publication. Check the revision and the live edition.
3. In **Publishing → Digest revisions**, use **Preview revision** to inspect a snapshot. Select one pending revision and choose **Approve and publish reviewed revision** or **Reject revision**. Reviewers need staff access and change permission for both digests and digest revisions. Preview access requires view permission on both.

Submitting an edition again supersedes its pending revision. If the new revision needs review, a previously published edition and feed card stay live until it is approved. API submissions return the live digest status separately from the new revision's state. A series can have a published digest with a pending correction.

## What publishes automatically

Each series has an **Auto publish** switch in Django admin (`Series.auto_publish`). It is off by default for a new series. Turning it off sends every later submission in that series to review.

| Digest | Scheduled job | Publishing behavior |
| --- | --- | --- |
| Morning Digest (`morning-digest`) | Daily | Follows the switch. No migration sets it, so check its value in admin. |
| GitHub AI Trending (`github-trending`) | Thursday | Publishes automatically. Migration 0017 turned the switch on. |
| AI in Healthcare (`medical-weekly`) | Monday | Publishes automatically after its citations and visual explainers validate. Migration 0017 turned the switch on, and the generator creates a missing series with it on. |

Even with the switch on, an automatic submission publishes only when the edition is new or already live. A rerun over a live edition replaces it immediately. If the edition exists as a draft, because it is awaiting review or was unpublished, a rerun stages another pending revision.

These routes differ from the scheduled jobs:

- `stage_github_trending` and `medical_weekly --draft` always stage a revision for review.
- External agents using `/api/intake/` never publish directly. Their submissions wait for review, and cannot replace a pending editor or pipeline revision. The API rejects submissions to `medical-weekly`.
- Digest drafts imported from the owner's Gmail follow the series switch. They are also rejected for `medical-weekly`.

## GitHub AI Trending

The Thursday job continues Smuse’s `github-trending` archive. Migration 0014 indexes its published projects. Migration 0015 makes the separate `github-weekly` archive inactive, preserving records and feed cards for staff. Its public URLs redirect to Trending. The December 8 issue does not take a number in this series.

The generator publishes new editions automatically while the series switch is on. To review an issue before it goes live, turn the switch off before the Thursday run.

### Replacing a published issue

Run the `github-weekly-roundup` job with `DATE` set to the issue's date. It replaces the issue at the same link with the same edition number, and does not email subscribers again. The page says when its repository data was collected. The earlier version stays under **Digest revisions** in the admin: select it and choose **Restore this published version**.

### Staging an edited issue

The existing Dagu job keeps its name and Thursday schedule. An edited issue always waits for review, even with automatic publishing on. Check for a duplicate submission from the old writer before approving one.

The [edited December 17 issue](editions/github-trending-2026-12-17.json) keeps twelve projects from the original issue and adds DeskDive. Its historical star gains come from the Smuse snapshot. Future runs collect repository state at review time and cannot reconstruct historical gains from those totals.

```sh
uv run python manage.py stage_github_trending research/editions/github-trending-2026-12-17.json --dry-run
uv run python manage.py stage_github_trending research/editions/github-trending-2026-12-17.json
```

The first command validates the content locally. The second requires the numbered archive and checks the date and edition number before staging. Approval updates the same digest and feed card, preserving the URL and first publication time. An unnumbered catch-up preceded Edition 1, so use the number from the payload or title. December 24 follows Edition 10 as Edition 11. A generated edition cannot supersede a pending editor submission.

### Choosing projects

The edition date is the last of seven UTC calendar days by default. The December 8 issue showed the value of actionable upgrade notes. Preserve which interfaces changed, what still works and one check a reader can run. Use a short note when a full decision card would repeat the story. Separate commits from published releases.

Trending ranks by **stars gained in the edition window**, cross-referenced with the newsletters cached in `NewsletterEmail` and the Hacker News and Lobsters threads in HackerStack. The score is the stars gained, plus half again if any newsletter mentioned the project, plus half again if there was a discussion. The rules live in `research/github_stars.py`.

The job first runs `sync_newsletters --cache`, which stores any newsletter the daily digest missed that week. If Gmail is down, the edition still goes ahead with what is cached.

Candidates come from GitHub search, GitHub's own weekly Trending pages, repositories linked in that week's newsletters and discussions, and the release watchlist. The gain itself always comes from GitHub's daily star history (`/repos/{owner}/{repo}/stargazers/history`), so a backdated run measures the right week. If a lookup fails during the scheduled run, the gain shown on GitHub Trending stands in for it. A project with neither is left out. The run fails, and Dagu retries it, when most lookups fail with nothing to stand in, or when GitHub's request limit leaves an edition short. Its last day is partial when the job runs that morning.

A mention counts when the newsletter or thread links to the repository or to a site carrying the project's name, or uses an unmistakable name such as `VoiceStudio`. A plain word like `orca` counts only next to its owner. Only cached newsletters are searched, so run `sync_newsletters --cache` before a manual run.

Substance, AI relevance and Jev act as filters and never change the order. They still remove curated lists, prompt collections and courses. One project per owner, three watchlist projects and two returning projects are the limits.

Jev and the writer receive the same release excerpt, capped at 900 characters. For long notes the collector can reserve space for a later upgrade instruction that mentions a flag or code identifier. The writer gets only current discussions. Earlier discussions remain in the research record.

Trending, Morning Digest, optional healthcare triage and HackerStack share the [pinned Jev version](../rohans_weblog/jev.py). To compare future GitHub runs, check each finding’s `jev_model`, `signal` and `novelty` together. An empty `jev_model` means the score has no recorded Jev version. Existing newsletter scores remain cached unless you use `--rescore`.

Earlier features are checked across the published archive. Up to two can return with a fresh qualifying release. Previews, drafts and short runner-up links do not consume a project's first feature.

The default is ten features plus up to two short radar links. Sections without a suitable story are omitted. Inspect the output without creating an edition or calling the writing models with `uv run python manage.py generate_github_roundup --dry-run --skip-jev --no-llm`. This still reads GitHub. Look at warnings and the API budget before interpreting a short issue.

Browse editions at `/digests/github-trending/`, search projects at `/digests/github-trending/projects/` or follow topics at `/digests/github-trending/topics/`. The archive index is maintained when an edition is saved. Use normal publishing actions so changes update the archive and feed together.

## AI in Healthcare

This series uses the `medical-weekly` slug. Its weekly job publishes automatically, while manually curated editions need review. It covers **both** clinical research workflows (trial design, patient screening/recruitment, EDC/eSource, site operations, monitoring, pharmacovigilance, RWE, regulatory writing) and clinical care operations (documentation, inbox, handoffs, triage, governance, build-vs-buy economics) for Principals, Product leaders, CxOs, and clinical teams.

### Automated weekly Dagu workflow

The Monday job ([`dags/healthcare-ai-digest.yaml`](../dags/healthcare-ai-digest.yaml), `0 8 * * 1` Pacific) runs `generate_medical_digest`, scanning three strictly temporal sources inside the edition lookback window (`--days 7` by default):

1. **Readwise** (Reader v3 saved articles/docs + v2 Export highlights & bookmarked tweets when `READWISE_TOKEN` is set; private `readwise.io/review/` URLs and tokens are never emitted)
2. **Email newsletters** (`NewsletterEmail` cached from Gmail, plus fresh sync; private Gmail links and tracking redirects are stripped)
3. **Hacker News** (local `hackerstack` DB + live HN Algolia temporal search filtered for AI/tech-centric clinical or medical stories)

PubMed, ClinicalTrials.gov, and public RSS feeds are off by default (available as opt-in flags). Signals appearing across multiple channels are merged and corroborated, previously published URLs are deduplicated, optional Jev triage scores strategic workflow depth, and OpenAI structured synthesis (with deterministic fallback) drafts each story with a `+ Go deeper` analysis and a validated `VisualExplainer`.

While the series switch is on, a new edition publishes once every story's citation matches the research run and its visual explainer validates. A failed check stops the submission. Unlike GitHub Trending, a generated run can supersede a pending editor revision for the same date, so approve or reject that revision before rerunning the job.

```sh
uv run python manage.py generate_medical_digest --dry-run --skip-jev --no-llm
uv run python manage.py generate_medical_digest --days 7 --max-items 5
```

### Manual citation staging (`medical_weekly`)

You can still curate an edition manually by identifier from [PubMed](https://www.ncbi.nlm.nih.gov/sites/books/NBK25499/) and [ClinicalTrials.gov](https://clinicaltrials.gov/data-api/api). Start with a decision a care or clinical-research team faces, keep editorial proposals distinct from study results, and never put inbox links, subscriber identifiers or private mail in an edition. Each story can supply its own `heading`, `kicker` and `action`. The edition supports a `lede` and `through_line`.

Optional `--triage` on collection sends only the public study title to Jev. The two suggestions identify a likely reader and a question to investigate. An unavailable key or failed suggestion leaves the citation available for manual review. These labels have no effect on selection, medical claims or publication.

Collect one or more numeric PMIDs or NCT identifiers in a development database. Append `--dry-run` to check the network response without writing a run.

```sh
uv run python manage.py medical_weekly --collect 43167898 NCT04280705
```

Create a local JSON file with the edition date, title and one to 25 curated stories. The placeholder text below illustrates the format only. Each story needs a distinct identifier from the collection. The command attaches the canonical source URL.

```json
{
  "date": "2026-12-11",
  "title": "Editorial draft",
  "stories": [
    {
      "id": "43167898",
      "title": "Replace with a verified headline",
      "summary": "Replace with the finding, study population and limitations.",
      "explainer": {
        "kind": "process",
        "title": "Study design",
        "rows": [
          {"label": "Participants", "detail": "Describe the study population."},
          {"label": "Measurement", "detail": "Describe the endpoint and timeframe."}
        ]
      }
    }
  ]
}
```

Use the collection's `run_id` in place of 42. Drafting reuses the stored citations without contacting a provider.

```sh
uv run python manage.py medical_weekly --draft edition.json --from-run 42 --dry-run
uv run python manage.py medical_weekly --draft edition.json --from-run 42
```

The second command stages a revision. Revise the file and repeat with the same date to replace a pending submission. Review through **Digest revisions**. The **Publish selected digests** action and external intake cannot publish medical drafts. The system checks source identity and figure structure. An editor must check scientific accuracy, including every number and comparison.

## Visuals

Any structured digest story can include an `explainer` object. Readers expand it on the page without a generation request. All formats require a short plain-text title.

| Kind | Additional fields |
| --- | --- |
| `process` or `timeline` | Two to eight rows with `label` and `detail` |
| `comparison` | Shared `unit` and two to eight rows with `label` and nonnegative `value` |
| `population` | `label`, integer `count` and integer `total` from 1 to 10,000 |

Run the focused checks with `uv run python manage.py test research publishing blog.test_intake blog.test_github_roundup`.
