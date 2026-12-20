"""Real GitHub operations against the sandbox repository only."""
import time

import httpx

from app.config import settings
from app.world.errors import WorldError
from app.world.faults import faultable

_client: httpx.Client | None = None
_repo: str | None = None


def configure(client: httpx.Client | None = None, repo: str | None = None) -> None:
    """Set the HTTP client and repo explicitly (tests use a fake GitHub)."""
    global _client, _repo
    _client, _repo = client, repo


def _http() -> tuple[httpx.Client, str]:
    global _client, _repo
    if _client is None:
        if not settings.github_token or not settings.github_repo:
            raise WorldError("GITHUB_TOKEN and GITHUB_REPO must be set")
        _client = httpx.Client(
            base_url="https://api.github.com",
            headers={"Authorization": f"Bearer {settings.github_token}",
                     "Accept": "application/vnd.github+json"},
            timeout=15,
        )
        _repo = settings.github_repo
    return _client, _repo or settings.github_repo


def _wait_in_list(http: httpx.Client, repo: str, number: int, state: str | None = None,
                  attempts: int = 10, delay: float = 1.0) -> bool:
    """GitHub's issue list can lag about a second behind a write.
    After create or close, wait until the list shows the change, so later
    lookups by marker are reliable. Returns False if it never showed up."""
    for _ in range(attempts):
        r = http.get(f"/repos/{repo}/issues",
                     params={"state": "all", "per_page": 100, "sort": "created", "direction": "desc"})
        r.raise_for_status()
        for item in r.json():
            if item["number"] == number and "pull_request" not in item and (state is None or item["state"] == state):
                return True
        time.sleep(delay)
    return False


def _tag(marker: str) -> str:
    return f"<!-- undoable:{marker} -->"


def _int(value, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise WorldError(f"{name} must be a whole number, got {value!r}")


@faultable("github.create_issue")
def create_issue(title: str, body: str, marker: str) -> dict:
    http, repo = _http()
    r = http.post(f"/repos/{repo}/issues", json={"title": title, "body": f"{body}\n\n{_tag(marker)}"})
    r.raise_for_status()
    data = r.json()
    _wait_in_list(http, repo, data["number"])
    return {"issue_number": data["number"], "state": data["state"]}


@faultable("github.close_issue")
def close_issue(issue_number) -> dict:
    http, repo = _http()
    n = _int(issue_number, "issue_number")
    r = http.patch(f"/repos/{repo}/issues/{n}", json={"state": "closed"})
    r.raise_for_status()
    _wait_in_list(http, repo, n, state="closed")
    return {"issue_number": n, "state": r.json()["state"]}


@faultable("github.get_issue")
def get_issue(issue_number) -> dict:
    http, repo = _http()
    n = _int(issue_number, "issue_number")
    r = http.get(f"/repos/{repo}/issues/{n}")
    if r.status_code == 404:
        return {"exists": False, "state": None, "comment_count": None}
    r.raise_for_status()
    data = r.json()
    return {"exists": True, "state": data["state"], "comment_count": data.get("comments", 0)}


@faultable("github.find_issue_by_marker")
def find_issue_by_marker(marker: str) -> dict:
    """Scans the 100 newest issues; plenty for a sandbox repository."""
    http, repo = _http()
    r = http.get(f"/repos/{repo}/issues", params={"state": "all", "per_page": 100, "sort": "created", "direction": "desc"})
    r.raise_for_status()
    for item in r.json():
        if "pull_request" in item:
            continue
        if _tag(marker) in (item.get("body") or ""):
            return {"exists": True, "issue_number": item["number"], "state": item["state"]}
    return {"exists": False, "issue_number": None, "state": None}
