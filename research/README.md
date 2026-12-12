# Digest research and editorial review

Run `uv run python manage.py migrate` before starting the web process or scheduler. The existing morning digest and GitHub commands and Dagu schedules stay in place. Their orchestration lives in `research/pipelines/`. Domain helpers remain in `blog/`. Publishing owns composition, revision decisions and feed distribution.

## Trace an edition

1. Open **Research → Research runs** in Django admin. Each non-preview invocation records its outcome, timing, selected options and available usage metrics. A blank cost means the provider did not supply a price.
2. Search **Research findings** for the project name or citation ID. A source has a stable identity across runs. Each finding freezes the available evidence for that run. GitHub records the final candidate pool, including unselected projects. Selection alone does not establish publication. Check the revision and the live edition.
3. In **Publishing → Digest revisions**, use **Preview revision** to inspect a snapshot. Select one pending revision and choose **Approve and publish reviewed revision** or **Reject revision**. Reviewers need staff access and change permission for both digests and digest revisions. Preview access requires view permission on both.

Submitting an edition again supersedes its pending revision. In manual series, a previously published edition and feed card stay live until the replacement is approved. Existing automatic series retain their publishing policy. API submissions return the live digest status separately from the new revision's state. A series can have a published digest with a pending correction.

## GitHub Weekly

The scheduled command searches for launches, active projects and small repositories across engineering topics. A push gets a project inspected. Publication requires a repository creation, stable release or linked discussion in the edition window. Ranking uses technical evidence, the event, release details and independent discussions, with optional Jev review. These signals indicate editorial relevance. They cannot prove adoption.

Up to three Hidden Gems slots are available to qualifying projects under 100 stars. A small project can also lead. Earlier features are checked across the published archive. Up to two can return with a fresh qualifying release. Previews, drafts and short runner-up links do not consume a project's first feature.

The default is ten features plus up to two short radar links. Sections without a suitable story are omitted. Inspect the output without creating an edition or calling the writing models with `uv run python manage.py generate_github_roundup --dry-run --skip-jev --no-llm`. This still reads GitHub. Look at warnings and the API budget before interpreting a short issue.

Browse editions at `/digests/github-weekly/`, search projects at `/digests/github-weekly/projects/` or follow topics at `/digests/github-weekly/topics/`. The archive index is populated by migration and maintained when an edition is saved. Use normal publishing actions so changes update the archive and feed together.

## Medical Weekly

Collection and drafting are manual. There is no scheduled medical job, automated selection or automatic publication. The command retrieves public citation metadata by identifier from [PubMed](https://www.ncbi.nlm.nih.gov/sites/books/NBK25499/) and [ClinicalTrials.gov](https://clinicaltrials.gov/data-api/api). Registry outcome names describe what a study measured. Verify the actual results and the story's interpretation against the underlying research before approval.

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

The second command stages a revision. Revise the file and repeat with the same date to replace a pending submission. Review through **Digest revisions**. Ordinary digest publishing actions and external intake cannot publish medical drafts. The system checks source identity and figure structure. An editor must check scientific accuracy, including every number and comparison.

## Visuals

Any structured digest story can include an `explainer` object. Readers expand it on the page without a generation request. All formats require a short plain-text title.

| Kind | Additional fields |
| --- | --- |
| `process` or `timeline` | Two to eight rows with `label` and `detail` |
| `comparison` | Shared `unit` and two to eight rows with `label` and nonnegative `value` |
| `population` | `label`, integer `count` and integer `total` from 1 to 10,000 |

Run the focused checks with `uv run python manage.py test research publishing blog.test_intake blog.test_github_roundup`.
