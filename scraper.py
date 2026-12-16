#!/usr/bin/env python3
"""AI Tools Scraper — Show HN, Launch HN & verified GitHub repositories.

Core engine shared by ``main.py`` (Apify Actor) and the local CLI.

Data sources (all public, no login required):
  * Hacker News Search API (Algolia) — stories from the last N days.
  * GitHub REST API — repository verification and enrichment (stars, forks,
    language, topics, last push, license, description).

Quality gate — only real AI tools and projects are kept:
  * the HN title must start with "Show HN:" or "Launch HN:" (product launches),
    OR the URL must point to a GitHub repository (github.com/<owner>/<repo>);
  * press, blog, newsletter, wiki, video and discussion platforms are rejected
    (finance.yahoo.com, lwn.net, gist.github.com, medium.com, reddit.com, ...);
  * discussion-style titles ("Ask HN", "Poll", questions ending with "?") and
    HN self-posts without an external URL are rejected;
  * GitHub URLs must resolve to a real, non-empty repository via the GitHub API
    (404 or empty repos are dropped).

Environment variables:
  GITHUB_TOKEN — optional GitHub personal access token. Without it the actor
  still works, using GitHub's anonymous 60 req/h limit; once the limit is hit,
  remaining repositories are kept as ``github_verified: false`` instead of
  failing the run.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests

BASE = Path(__file__).resolve().parent

HN_API = "https://hn.algolia.com/api/v1/search_by_date"
GITHUB_API = "https://api.github.com/repos"
GITHUB_API_VERSION = "2022-11-28"
USER_AGENT = "ai-tools-scraper/1.0 (+https://apify.com)"

DEFAULT_QUERIES = [
    "Show HN AI", "Launch HN", "AI agent", "LLM", "AI tool",
    "n8n automation", "AI SaaS", "chatbot", "generative AI", "AI workflow",
]

AI_TERMS = {
    "ai", "llm", "llms", "gpt", "agent", "agents", "agentic", "automation", "automate",
    "voice", "image", "video", "seo", "chatbot", "ml", "machine", "learning", "model",
    "models", "nlp", "rag", "copilot", "generative", "genai", "neural", "transcription",
    "tts", "asr", "diffusion", "prompt", "embedding", "embeddings", "vision",
    "multimodal", "assistant", "mcp", "inference", "fine-tuning", "finetuning",
}

# Press, blog, newsletter, wiki, video and discussion platforms. Matched by exact
# domain or any subdomain (e.g. "blog.medium.com").
BLOCK_DOMAINS = {
    # discussion / social / video
    "news.ycombinator.com", "twitter.com", "x.com", "youtube.com", "youtu.be",
    "reddit.com", "facebook.com", "instagram.com", "tiktok.com", "linkedin.com",
    "quora.com", "stackoverflow.com", "stackexchange.com", "producthunt.com",
    "discord.com", "discord.gg", "t.me", "telegram.me", "threads.net", "mastodon.social",
    # blog / newsletter / content platforms
    "medium.com", "substack.com", "dev.to", "hashnode.com", "hashnode.dev",
    "blogspot.com", "wordpress.com", "tumblr.com", "ghost.io", "telegraph.ph",
    "gist.github.com", "raw.githubusercontent.com", "pastebin.com", "hackmd.io",
    "notion.site", "docs.google.com", "forms.gle", "sites.google.com",
    # wikis / papers
    "wikipedia.org", "wikimedia.org", "arxiv.org", "semanticscholar.org",
    "paperswithcode.com", "scholar.google.com", "doi.org",
    # press / news
    "finance.yahoo.com", "yahoo.com", "lwn.net", "techcrunch.com", "theverge.com",
    "arstechnica.com", "wired.com", "engadget.com", "zdnet.com", "cnet.com",
    "bloomberg.com", "reuters.com", "cnbc.com", "forbes.com", "ft.com",
    "nytimes.com", "wsj.com", "bbc.com", "bbc.co.uk", "theguardian.com",
    "economist.com", "businessinsider.com", "axios.com", "theinformation.com",
    "venturebeat.com", "theregister.com", "phoronix.com", "tomshardware.com",
    "thenextweb.com", "mashable.com", "slate.com", "vice.com", "noemamag.com",
    "news.umich.edu", "umich.edu", "blog.klabbet.com",
}

# GitHub first path segments that are NOT repository owners.
RESERVED_GITHUB_OWNERS = {
    "about", "account", "apps", "blog", "business", "careers", "codespaces",
    "collections", "contact", "copilot", "customer-stories", "dashboard",
    "enterprise", "events", "explore", "features", "gists", "git-guides",
    "issues", "join", "login", "logout", "marketplace", "mobile", "new",
    "notifications", "open-source", "organizations", "orgs", "packages",
    "pricing", "pulls", "readme", "resources", "search", "security", "settings",
    "signup", "site", "solutions", "sponsors", "stars", "topics", "trending",
    "users", "wiki", "www",
}

LAUNCH_PREFIX_RE = re.compile(r"^\s*(?:Show|Launch)\s+HN\s*[:\-–—]\s*(.+)$", re.I)
NAME_SPLIT_RE = re.compile(r"\s+[–—\-:]\s+")
DISCUSSION_TITLE_RE = re.compile(
    r"^\s*(?:Ask|Tell|Poll|Show|Launch)\s+HN\b|^\s*(?:Ask|Tell|Poll|Discuss)\b", re.I
)
GH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")

FIELDS = [
    "name", "domain", "tagline", "url", "kind", "points", "comments", "ai_score",
    "hn_title", "hn_url", "hn_id", "author", "created_at",
    "github_repo", "github_verified", "github_enriched", "github_stars", "github_forks",
    "github_language", "github_topics", "github_pushed", "github_license",
    "github_archived", "github_description",
]


# --------------------------------------------------------------------------- #
# URL / text helpers
# --------------------------------------------------------------------------- #
def domain_of(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower().strip()
    except Exception:  # noqa: BLE001
        return ""
    host = host.split("@")[-1].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def clean_url(url: str) -> str:
    """Drop tracking parameters (utm_*, ref, fbclid, ...)."""
    try:
        u = urlparse(url)
    except Exception:  # noqa: BLE001
        return url
    drop = {"ref", "fbclid", "gclid", "mc_cid", "mc_eid"}
    q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
         if k.lower() not in drop and not k.lower().startswith("utm_")]
    return urlunparse((u.scheme, u.netloc.lower(), u.path, u.params, urlencode(q), ""))


def is_blocked_domain(domain: str) -> bool:
    if not domain:
        return True
    return any(domain == b or domain.endswith("." + b) for b in BLOCK_DOMAINS)


def github_repo(url: str) -> str | None:
    """Return 'owner/repo' for real GitHub repository URLs, otherwise None.

    Rejects gists, raw files, GitHub pages that are not repositories
    (/features, /topics, /marketplace, /sponsors, ...).
    """
    if domain_of(url) != "github.com":
        return None
    segments = [s for s in urlparse(url).path.split("/") if s]
    if len(segments) < 2:
        return None
    owner, repo = segments[0], re.sub(r"\.git$", "", segments[1])
    if owner.lower() in RESERVED_GITHUB_OWNERS:
        return None
    if not owner or not repo or not GH_SEGMENT_RE.match(owner) or not GH_SEGMENT_RE.match(repo):
        return None
    if repo in (".", ".."):
        return None
    return f"{owner}/{repo}"


def title_parts(raw_title: str) -> tuple[str, str]:
    """'Show HN: Foo – description' -> ('Foo', 'description')."""
    t = LAUNCH_PREFIX_RE.sub(r"\1", (raw_title or "").strip(), count=1).strip()
    parts = NAME_SPLIT_RE.split(t, maxsplit=1)
    name = parts[0].strip(" -–—:")[:80]
    tagline = parts[1].strip() if len(parts) > 1 else ""
    return name or t[:80], tagline[:300]


def ai_score(text: str) -> int:
    words = set(re.findall(r"[a-z0-9\+]+", (text or "").lower()))
    return len(words & AI_TERMS)


# --------------------------------------------------------------------------- #
# Hacker News (Algolia)
# --------------------------------------------------------------------------- #
def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    return s


def http_get_json(
    session: requests.Session,
    url: str,
    *,
    params: dict | None = None,
    headers: dict | None = None,
    timeout: int = 25,
    retries: int = 3,
    backoff: float = 2.0,
):
    """GET JSON with retries on 429/5xx and network errors."""
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            r = session.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code in (429, 500, 502, 503, 504):
                raise RuntimeError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < retries - 1:
                time.sleep(backoff * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last_err}")


def fetch_hn(
    session: requests.Session,
    query: str,
    min_points: int,
    days: int,
    hits: int = 100,
) -> list[dict]:
    cutoff = int(time.time()) - days * 86400
    params = {
        "query": query,
        "tags": "story",
        "hitsPerPage": hits,
        "numericFilters": f"created_at_i>{cutoff},points>={min_points}",
    }
    try:
        data = http_get_json(session, HN_API, params=params)
    except Exception as e:  # noqa: BLE001
        print(f"  ! query '{query}' failed: {e}", file=sys.stderr)
        return []
    return data.get("hits", []) or []


# --------------------------------------------------------------------------- #
# GitHub API — verification + enrichment (optional token, safe fallback)
# --------------------------------------------------------------------------- #
class GitHubClient:
    """Thin GitHub REST client with optional token and graceful rate-limit handling."""

    def __init__(self, token: str | None = None, session: requests.Session | None = None):
        self.token = (token or "").strip() or None
        self.session = session or _session()
        self.rate_limited = False
        self.calls = 0

    def _headers(self) -> dict:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": GITHUB_API_VERSION}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def _note_rate_limit(self, r: requests.Response) -> None:
        remaining = r.headers.get("X-RateLimit-Remaining")
        if remaining is not None and remaining.isdigit() and int(remaining) == 0:
            self.rate_limited = True

    def _html_verify(self, repo: str) -> tuple[str, dict]:
        """Rate-limit-safe existence check via the public repository page.

        No API quota is used. Confirms the repository exists (HTTP 200) but provides
        no metadata (stars/language stay empty).
        """
        time.sleep(0.6)
        try:
            r = self.session.get(f"https://github.com/{repo}", timeout=20,
                                 headers={"Accept": "text/html"})
        except Exception as e:  # noqa: BLE001
            return "unverified", {"github_error": str(e)[:160]}
        if r.status_code == 200:
            return "verified_html", {}
        if r.status_code in (404, 410):
            return "not_found", {}
        return "unverified", {"github_error": f"HTTP {r.status_code}"}

    def repo_info(self, repo: str) -> tuple[str, dict]:
        """Return (status, payload).

        status: "verified" (API metadata) | "verified_html" (existence only) |
                "not_found" | "unverified"
        """
        if self.rate_limited and not self.token:
            return self._html_verify(repo)
        for attempt in range(3):
            if self.token:
                time.sleep(0.1)  # keep well under 5000 req/h
            else:
                time.sleep(0.7)  # anonymous 60 req/h
            try:
                r = self.session.get(f"{GITHUB_API}/{repo}", headers=self._headers(), timeout=20)
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    return "unverified", {"github_error": str(e)[:160]}
                time.sleep(2 * (attempt + 1))
                continue
            self.calls += 1
            self._note_rate_limit(r)
            if r.status_code == 200:
                d = r.json()
                if not isinstance(d, dict) or d.get("message"):
                    return "not_found", {}
                if d.get("size") == 0:
                    # Empty repository — not a real project.
                    return "not_found", {"github_error": "empty repository"}
                return "verified", {
                    "github_stars": d.get("stargazers_count"),
                    "github_forks": d.get("forks_count"),
                    "github_language": d.get("language") or "",
                    "github_topics": ", ".join(d.get("topics") or [])[:200],
                    "github_pushed": (d.get("pushed_at") or "")[:10],
                    "github_license": ((d.get("license") or {}).get("spdx_id") or ""),
                    "github_archived": bool(d.get("archived")),
                    "github_description": (d.get("description") or "")[:300],
                }
            if r.status_code in (404, 410):
                return "not_found", {}
            if r.status_code == 451:
                return "not_found", {}
            if r.status_code in (403, 429):
                # Primary or secondary rate limit.
                if not self.token:
                    self.rate_limited = True
                    return self._html_verify(repo)
                retry_after = r.headers.get("Retry-After")
                wait = int(retry_after) if (retry_after or "").isdigit() else 5 * (attempt + 1)
                if attempt == 2:
                    return "unverified", {"github_error": f"HTTP {r.status_code}"}
                time.sleep(min(wait, 30))
                continue
            if r.status_code >= 500:
                if attempt == 2:
                    return "unverified", {"github_error": f"HTTP {r.status_code}"}
                time.sleep(2 * (attempt + 1))
                continue
            return "unverified", {"github_error": f"HTTP {r.status_code}"}
        return "unverified", {}


# --------------------------------------------------------------------------- #
# Core collection
# --------------------------------------------------------------------------- #
def collect(
    queries: list[str] | None = None,
    max_items: int = 300,
    min_points: int = 5,
    days: int = 365,
    enrich_github: bool = True,
    github_token: str | None = None,
    log: Callable[[str], None] = print,
) -> tuple[list[dict], dict]:
    """Collect AI tools from Show HN / Launch HN and verified GitHub repos."""
    queries = [q.strip() for q in (queries or DEFAULT_QUERIES) if q and q.strip()]
    if not queries:
        queries = list(DEFAULT_QUERIES)
    session = _session()
    gh = GitHubClient(github_token or os.environ.get("GITHUB_TOKEN"), session)
    if gh.token:
        log("GitHub: token detected (5000 req/h limit).")
    else:
        log("GitHub: no GITHUB_TOKEN — anonymous 60 req/h limit, graceful fallback enabled.")

    raw: dict[str, dict] = {}
    for q in queries:
        hits = fetch_hn(session, q, min_points, days)
        log(f"  HN '{q}': {len(hits)} hits")
        for h in hits:
            oid = h.get("objectID")
            if oid:
                raw.setdefault(oid, h)

    candidates: dict[str, dict] = {}
    rejected: dict[str, int] = {
        "no_url": 0, "blocked_domain": 0, "not_launch_or_github": 0,
        "discussion_title": 0, "low_ai_score": 0, "github_not_found_or_empty": 0,
    }

    for h in raw.values():
        url = (h.get("url") or "").strip()
        if not url:
            rejected["no_url"] += 1
            continue
        dom = domain_of(url)
        if is_blocked_domain(dom):
            rejected["blocked_domain"] += 1
            continue
        title = (h.get("title") or "").strip()
        repo = github_repo(url)
        is_launch = bool(LAUNCH_PREFIX_RE.match(title))
        if not is_launch and repo is None:
            rejected["not_launch_or_github"] += 1
            continue
        # Discussion-style posts are never catalogued.
        if DISCUSSION_TITLE_RE.match(title) and not is_launch:
            rejected["discussion_title"] += 1
            continue
        if is_launch:
            # A launch title that is a question is a discussion post, not a product.
            if title.rstrip().endswith("?") or len(title) < 12:
                rejected["discussion_title"] += 1
                continue
        text = f"{title} {h.get('story_text') or ''}"
        score = ai_score(text)
        if is_launch and score < 1:
            rejected["low_ai_score"] += 1
            continue
        if repo is not None and not is_launch and score < 2:
            rejected["low_ai_score"] += 1
            continue

        name, tagline = title_parts(title) if is_launch else (title[:80], "")
        if not is_launch and repo:
            # Pure GitHub submission: use repo name as product name.
            name = repo.split("/")[-1][:80]
        canonical_url = f"https://github.com/{repo}" if repo else clean_url(url)
        row = {
            "name": name,
            "domain": "github.com" if repo else dom,
            "tagline": tagline or title[:200],
            "url": canonical_url,
            "kind": "open-source" if repo else "product",
            "points": h.get("points") or 0,
            "comments": h.get("num_comments") or 0,
            "ai_score": score,
            "hn_title": title,
            "hn_url": f"https://news.ycombinator.com/item?id={h.get('objectID')}",
            "hn_id": h.get("objectID"),
            "author": h.get("author") or "",
            "created_at": (h.get("created_at") or "")[:10],
            "github_repo": repo or "",
        }
        # Dedupe: GitHub repos by owner/repo (case-insensitive), products by domain.
        key = repo.lower() if repo else dom
        prev = candidates.get(key)
        if prev is None or (row["points"], row["ai_score"]) > (prev["points"], prev["ai_score"]):
            candidates[key] = row

    # Sort before enrichment so we only call GitHub for records that can make the cut.
    rows = sorted(candidates.values(), key=lambda r: (-r["points"], -r["ai_score"]))
    if max_items > 0:
        rows = rows[:max_items]

    verified = 0
    verified_html = 0
    not_found = 0
    unverified = 0
    for r in rows:
        repo = r.get("github_repo")
        if repo:
            status, meta = gh.repo_info(repo)
            if status == "not_found":
                r["_drop"] = True
                rejected["github_not_found_or_empty"] += 1
                not_found += 1
                continue
            r["github_verified"] = status in ("verified", "verified_html")
            r["github_enriched"] = status == "verified" and bool(enrich_github)
            if status == "verified":
                verified += 1
                if enrich_github:
                    r.update(meta)
                else:
                    r.update({k: "" for k in (
                        "github_stars", "github_forks", "github_language", "github_topics",
                        "github_pushed", "github_license", "github_description",
                    )})
                    r["github_archived"] = ""
            elif status == "verified_html":
                verified_html += 1
                r.update({k: "" for k in (
                    "github_stars", "github_forks", "github_language", "github_topics",
                    "github_pushed", "github_license", "github_description",
                )})
                r["github_archived"] = ""
            else:
                unverified += 1
                r.update({k: "" for k in (
                    "github_stars", "github_forks", "github_language", "github_topics",
                    "github_pushed", "github_license", "github_description",
                )})
                r["github_archived"] = ""
        else:
            r["github_verified"] = ""
            r["github_enriched"] = ""
        r.setdefault("github_stars", "")
        r.setdefault("github_forks", "")
        r.setdefault("github_language", "")
        r.setdefault("github_topics", "")
        r.setdefault("github_pushed", "")
        r.setdefault("github_license", "")
        r.setdefault("github_archived", "")
        r.setdefault("github_description", "")

    # Drop repositories that failed verification (404 / empty), then re-trim.
    rows = [r for r in rows if not r.pop("_drop", False)]
    if max_items > 0:
        rows = rows[:max_items]
    for r in rows:
        r.pop("_drop", None)

    stats = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "queries": len(queries),
        "unique_hn_stories": len(raw),
        "rejected": rejected,
        "rejected_total": sum(rejected.values()),
        "records": len(rows),
        "github_repos": sum(1 for r in rows if r.get("github_repo")),
        "github_verified": verified + verified_html,
        "github_verified_api": verified,
        "github_verified_html_fallback": verified_html,
        "github_unverified_api_limit": unverified,
        "github_not_found_dropped": not_found,
        "github_token_used": bool(gh.token),
        "top_10_domains": [r["domain"] for r in rows[:10]],
        "median_points": (sorted(r["points"] for r in rows)[len(rows) // 2] if rows else 0),
    }
    return rows, stats


# --------------------------------------------------------------------------- #
# Local output (CLI)
# --------------------------------------------------------------------------- #
def write_csv(path: str | Path, rows: Iterable[dict], fieldnames: list[str] | None = None) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = list(rows)
    if fieldnames is None:
        fieldnames = list(rows[0].keys()) if rows else []
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v)
                        for k, v in row.items()})
    return len(rows)


def write_json(path: str | Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def save(rows: list[dict], stats: dict, out_dir: str | Path | None = None) -> tuple[Path, Path]:
    out = Path(out_dir) if out_dir else BASE / "data"
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    csv_path = out / f"ai-tools-{day}.csv"
    write_csv(csv_path, rows, FIELDS)
    write_json(out / "ai-tools-latest.json", rows)
    write_json(out / "stats.json", stats)
    return csv_path, out / "ai-tools-latest.json"


def main() -> None:
    ap = argparse.ArgumentParser(description="AI tools scraper (Show HN / Launch HN / GitHub)")
    ap.add_argument("--max", type=int, default=300)
    ap.add_argument("--min-points", type=int, default=5)
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--no-github", action="store_true", help="skip GitHub enrichment")
    ap.add_argument("--query", action="append", default=None)
    ap.add_argument("--github-token", default=None, help="defaults to $GITHUB_TOKEN")
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args()

    print(f"Fetching Show HN / Launch HN from the last {args.days} days...")
    rows, stats = collect(
        queries=args.query,
        max_items=args.max,
        min_points=args.min_points,
        days=args.days,
        enrich_github=not args.no_github,
        github_token=args.github_token,
    )
    csv_path, _ = save(rows, stats, args.out_dir)
    print(f"\nOK: {len(rows)} AI tools -> {csv_path}")
    print(f"  GitHub: {stats['github_verified']} verified "
          f"({stats['github_verified_api']} API, {stats['github_verified_html_fallback']} page fallback), "
          f"{stats['github_unverified_api_limit']} unverified, "
          f"{stats['github_not_found_dropped']} dropped (not found/empty)")
    print(f"  rejected: {stats['rejected_total']} | median points: {stats['median_points']}")
    print("  top 10 domains:", ", ".join(stats["top_10_domains"]))


if __name__ == "__main__":
    main()
