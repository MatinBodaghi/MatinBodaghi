#!/usr/bin/env python3
"""Update profile README metrics using the GitHub REST API (stdlib only)."""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import gzip
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

START_MARKER = "<!-- GITHUB-STATS:START -->"
END_MARKER = "<!-- GITHUB-STATS:END -->"
API_BASE = "https://api.github.com"


def github_get(path: str, token: str | None = None, retries: int = 3) -> object:
    """Perform a GET request against the GitHub REST API with small retries."""
    url = path if path.startswith("http") else f"{API_BASE}{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Accept-Encoding": "gzip",
        "User-Agent": "MatinBodaghi-Profile-Stats-Updater",
        "X-GitHub-Api-Version": "2022-11-28",
        "Connection": "close",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code >= 500 and attempt < retries:
                last_exc = exc
                time.sleep(attempt)
                continue
            raise RuntimeError(
                f"GitHub API error {exc.code} for {url}: {body}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(attempt)
                continue

    raise RuntimeError(f"GitHub API request failed for {url}: {last_exc}") from last_exc


def fetch_public_repos(username: str, token: str | None = None) -> list[dict]:
    """Fetch all non-fork public repositories owned by the user."""
    repos: list[dict] = []
    page = 1
    encoded = urllib.parse.quote(username)

    while True:
        batch = github_get(
            f"/users/{encoded}/repos?type=owner&sort=updated&per_page=100&page={page}",
            token=token,
        )
        if not isinstance(batch, list) or not batch:
            break
        repos.extend(
            repo
            for repo in batch
            if not repo.get("fork")
            and not repo.get("private")
            and repo.get("name", "").lower() != username.lower()
        )
        if len(batch) < 100:
            break
        page += 1

    return repos


def sanitize_cell(text: str | None, fallback: str = "—") -> str:
    if not text:
        return fallback
    cleaned = " ".join(text.replace("|", "\\|").split())
    return cleaned if cleaned else fallback


def build_stats_markdown(user: dict, repos: list[dict]) -> str:
    total_stars = sum(int(r.get("stargazers_count", 0)) for r in repos)
    total_forks = sum(int(r.get("forks_count", 0)) for r in repos)
    followers = int(user.get("followers", 0))
    public_repos = int(user.get("public_repos", len(repos)))

    lang_counts = collections.Counter(
        r["language"] for r in repos if r.get("language")
    )
    top_languages = (
        ", ".join(f"`{lang}` ({count})" for lang, count in lang_counts.most_common(5))
        if lang_counts
        else "—"
    )

    sorted_repos = sorted(
        repos,
        key=lambda r: (
            int(r.get("stargazers_count", 0)),
            r.get("pushed_at") or "",
        ),
        reverse=True,
    )

    updated_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    lines = [
        START_MARKER,
        f"| Metric | Value |",
        f"| :--- | ---: |",
        f"| Public Repositories | {public_repos} |",
        f"| Total Stars | {total_stars} |",
        f"| Total Forks | {total_forks} |",
        f"| Followers | {followers} |",
        "",
        f"**Top Languages:** {top_languages}",
        "",
        "| Repository | Language | Stars | Description |",
        "| :--- | :--- | ---: | :--- |",
    ]

    for repo in sorted_repos[:8]:
        name = repo["name"]
        html_url = repo["html_url"]
        lang = sanitize_cell(repo.get("language"))
        stars = int(repo.get("stargazers_count", 0))
        desc = sanitize_cell(repo.get("description"))
        lines.append(f"| [{name}]({html_url}) | {lang} | {stars} | {desc} |")

    lines.extend(
        [
            "",
            f"<sub>Updated via GitHub REST API on {updated_at}</sub>",
            END_MARKER,
        ]
    )
    return "\n".join(lines)


def replace_section(content: str, replacement: str) -> str:
    pattern = re.compile(
        re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER),
        re.DOTALL,
    )
    if not pattern.search(content):
        raise RuntimeError(
            f"Markers {START_MARKER} ... {END_MARKER} not found in target file."
        )
    return pattern.sub(lambda _: replacement, content, count=1)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Update GitHub profile README stats from the GitHub REST API."
    )
    parser.add_argument(
        "--username",
        default=os.getenv("GITHUB_USER")
        or os.getenv("GITHUB_REPOSITORY_OWNER")
        or "MatinBodaghi",
        help="GitHub username to inspect.",
    )
    parser.add_argument(
        "--readme",
        type=pathlib.Path,
        default=pathlib.Path("README.md"),
        help="Path to the README file containing the marker comments.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print generated markdown without modifying the README file.",
    )
    args = parser.parse_args()

    token = os.getenv("GITHUB_TOKEN")
    user = github_get(f"/users/{urllib.parse.quote(args.username)}", token=token)
    if not isinstance(user, dict):
        raise RuntimeError("Unexpected user response from GitHub API.")

    repos = fetch_public_repos(args.username, token=token)
    block = build_stats_markdown(user, repos)

    if args.dry_run:
        print(block)
        return 0

    original = args.readme.read_text(encoding="utf-8")
    updated = replace_section(original, block)

    if updated != original:
        args.readme.write_text(updated, encoding="utf-8")
        print(f"Updated {args.readme} with stats for @{args.username}.")
    else:
        print(f"No changes needed in {args.readme}.")

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
