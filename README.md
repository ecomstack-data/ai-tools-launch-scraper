# AI Tools Scraper — Show HN, Launch HN & GitHub

Extract **real AI tools and open-source projects** from Hacker News and GitHub — not blog posts, press articles or discussion threads.

This Actor watches Hacker News for **Show HN** and **Launch HN** posts, keeps only AI-related product launches plus GitHub repositories, verifies every repository against GitHub, and enriches it with stars, primary language, topics, last push date, license and description. The result is a clean, deduplicated dataset ready for lead generation, market research, newsletters, directories or AI training pipelines.

---

## What it does

- **Hacker News (Show HN / Launch HN)** — queries the public Algolia HN Search API for stories from the last `days`, above `minPoints`.
- **Strict quality gate** — only genuine AI product launches and repositories survive:
  - rejects press, blog, newsletter, wiki, video and discussion platforms (`finance.yahoo.com`, `lwn.net`, `gist.github.com`, `medium.com`, `substack.com`, `techcrunch.com`, `reddit.com`, `youtube.com`, …);
  - rejects stories that are not Show HN / Launch HN launches, HN self-posts without an external URL, and discussion-style titles (`Ask HN`, `Poll`, questions ending with `?`);
  - for GitHub URLs, rejects gists, raw files and non-repository pages (`/features`, `/topics`, `/marketplace`, `/sponsors`, …).
- **GitHub verification + enrichment** — every repository is checked via the GitHub API (`404` and empty repositories are dropped) and enriched with `github_stars`, `github_forks`, `github_language`, `github_topics`, `github_pushed`, `github_license`, `github_archived` and `github_description`.
- **Optional GitHub token** — add a token to raise the GitHub API limit from 60 to 5,000 requests/hour. **No token is required**; see [GitHub token & safe fallback](#github-token--safe-fallback).
- **Deduplication** — products are deduplicated by domain, repositories by `owner/repo`. The highest-voted entry wins.
- **Sorting & limits** — records are sorted by Hacker News points (then AI relevance) and trimmed to `maxItems`.

---

## Data sources

| Source | Endpoint | Auth |
| --- | --- | --- |
| Hacker News Search | `hn.algolia.com/api/v1/search_by_date` | None (public) |
| GitHub REST API | `api.github.com/repos/{owner}/{repo}` | Optional token |

Both sources are public. The Actor does not log in, does not scrape private data and does not bypass any paywall or access control.

---

## Input

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `queries` | array of strings | 10 built-in AI queries | Hacker News search queries, e.g. `["Show HN AI", "Launch HN", "LLM"]`. Each query returns up to 100 stories. |
| `maxItems` | integer (1–5000) | `300` | Maximum number of records pushed to the dataset. |
| `minPoints` | integer | `5` | Minimum number of Hacker News upvotes. |
| `days` | integer (1–3650) | `365` | Look-back window in days. |
| `enrichGithub` | boolean | `true` | Fetch stars, language, topics, license etc. from GitHub. Repositories are verified either way; with `false` the enrichment fields are left empty. |
| `githubToken` | string (secret, optional) | — | GitHub personal access token. Raises the API limit from 60 to 5,000 req/h. |

### Example input

```json
{
  "queries": ["Show HN AI", "Launch HN", "AI agent", "LLM", "AI workflow"],
  "maxItems": 300,
  "minPoints": 5,
  "days": 365,
  "enrichGithub": true
}
```

---

## Output

One dataset item per tool/project. Example:

```json
{
  "name": "Aidlc",
  "domain": "github.com",
  "tagline": "Adaptive workflow steering rules for AI coding agents",
  "url": "https://github.com/awslabs/aidlc-workflows",
  "kind": "open-source",
  "points": 152,
  "comments": 41,
  "ai_score": 3,
  "hn_title": "Show HN: Aidlc – Adaptive workflow steering rules for AI coding agents",
  "hn_url": "https://news.ycombinator.com/item?id=49241679",
  "hn_id": "49241679",
  "author": "riordan",
  "created_at": "2026-08-10",
  "github_repo": "awslabs/aidlc-workflows",
  "github_verified": true,
  "github_enriched": true,
  "github_stars": 1240,
  "github_forks": 87,
  "github_language": "Python",
  "github_topics": "ai, agents, workflow",
  "github_pushed": "2026-12-14",
  "github_license": "MIT",
  "github_archived": false,
  "github_description": "Adaptive workflow steering rules for AI coding agents."
}
```

### Dataset fields

| Field | Description |
| --- | --- |
| `name` | Tool name parsed from the HN title (or repository slug). |
| `domain` | Product domain; `github.com` for open-source projects. |
| `tagline` | Short description parsed from the HN title. |
| `url` | Canonical URL (tracking parameters removed). |
| `kind` | `product` (Show HN / Launch HN website) or `open-source` (GitHub repository). |
| `points` / `comments` | Hacker News upvotes and comment count. |
| `ai_score` | Count of AI-related keywords in the title/story text. |
| `hn_title`, `hn_url`, `hn_id`, `author`, `created_at` | Original Hacker News metadata. |
| `github_repo` | `owner/repo` slug (empty for non-GitHub products). |
| `github_verified` | `true` if the repository exists (GitHub API or public page fallback). |
| `github_enriched` | `true` if metadata came from the GitHub API. |
| `github_stars`, `github_forks`, `github_language`, `github_topics`, `github_pushed`, `github_license`, `github_archived`, `github_description` | Repository metadata. |

The Key-Value Store also receives a `STATS` record with totals and a breakdown of rejected items by reason.

---

## GitHub token & safe fallback

The Actor works with **no token at all**:

1. With a token (`githubToken` input or `GITHUB_TOKEN` environment variable) GitHub allows 5,000 requests/hour — full enrichment for every repository.
2. Without a token, the anonymous limit is 60 requests/hour. When it is reached, the Actor does **not** fail and does **not** drop records: it falls back to checking the public repository page (`github.com/owner/repo`), which uses no API quota. Those repositories are still verified (`github_verified: true`), only the enrichment fields stay empty until a run with a token is made.
3. Repositories that do not exist (`404`) or are empty are always dropped.

Recommended: create a fine-grained GitHub token with read-only access to public repositories and paste it into `githubToken` (it is stored as a secret in the Apify Console).

---

## Usage

### Apify Console / API

Run the Actor from the Apify Console or start it via the API:

```bash
curl -X POST "https://api.apify.com/v2/acts/YOUR_USERNAME~ai-tools-scraper-show-hn/runs?token=APIFY_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"queries": ["Show HN AI", "Launch HN"], "maxItems": 200, "minPoints": 10, "days": 180}'
```

### Local development

```bash
pip install -r requirements.txt

# Set a token to avoid the anonymous GitHub limit (optional)
export GITHUB_TOKEN=ghp_...

# Run as an Apify Actor locally
APIFY_LOCAL_STORAGE_DIR=./storage python main.py

# Or use the standalone CLI (writes CSV + JSON into ./data)
python scraper.py --max 300 --min-points 5 --days 365
```

With the Apify CLI installed, `apify run` reads `storage/INPUT.json` and stores the dataset in `storage/datasets/default/`.

### Deploy to Apify

```bash
apify push
```

or connect the GitHub repository in the Apify Console (the `Dockerfile` is based on `apify/actor-python:3.12`).

---

## Notes & limitations

- The Algolia HN API is public and unauthenticated; very large `days` values (multiple years) combined with many queries can take longer but are still well within the default 256 MB memory limit.
- GitHub search results depend on the repositories' own metadata (stars, language). A repository without a detected license or topics simply has empty fields.
- "AI relevance" is keyword-based (`ai`, `llm`, `agent`, `mcp`, `rag`, `diffusion`, …); every record is still a verified Show HN / Launch HN submission or a GitHub repository.
- Hacker News points and comment counts are a snapshot taken at run time.

---

## Suggested pricing

This Actor is a natural fit for **pay per result** (e.g. $2–$4 per 1,000 results) or **per run** pricing on Apify Store. The dataset is small, high-signal and cheap to produce (one run takes about a minute).

---

## Support

Questions, bug reports or feature requests: **ecomstack.index@gmail.com**
