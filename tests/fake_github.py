import json
import re

import httpx


class FakeGitHub:
    """A tiny in-memory GitHub for tests (issues, labels, comments)."""

    def __init__(self):
        self.issues: list[dict] = []
        self.labels: dict[int, list[str]] = {}
        self.comments: dict[int, dict] = {}
        self._next_comment = 1000
        self.hide_next_lists = 0  # simulates GitHub's list lagging behind writes

    def _issue(self, issue: dict) -> dict:
        n = issue["number"]
        return {**issue, "comments": sum(1 for c in self.comments.values() if c["issue"] == n)}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}

        if method == "POST" and path == "/repos/o/r/issues":
            issue = {"number": len(self.issues) + 1, "state": "open", "title": body["title"], "body": body["body"]}
            self.issues.append(issue)
            self.labels[issue["number"]] = []
            return httpx.Response(201, json=self._issue(issue))
        if method == "GET" and path == "/repos/o/r/issues":
            visible = list(self.issues)
            if self.hide_next_lists > 0:
                self.hide_next_lists -= 1
                visible = visible[:-1]
            return httpx.Response(200, json=[self._issue(i) for i in reversed(visible)])

        m = re.fullmatch(r"/repos/o/r/issues/comments/(\d+)", path)
        if m:
            cid = int(m.group(1))
            if cid not in self.comments:
                return httpx.Response(404, json={"message": "Not Found"})
            if method == "DELETE":
                del self.comments[cid]
                return httpx.Response(204)
            return httpx.Response(200, json={"id": cid})

        m = re.fullmatch(r"/repos/o/r/issues/(\d+)/comments", path)
        if m and method == "POST":
            cid = self._next_comment
            self._next_comment += 1
            self.comments[cid] = {"issue": int(m.group(1)), "body": body["body"]}
            return httpx.Response(201, json={"id": cid})

        m = re.fullmatch(r"/repos/o/r/issues/(\d+)/labels", path)
        if m:
            n = int(m.group(1))
            if n > len(self.issues):
                return httpx.Response(404, json={"message": "Not Found"})
            if method == "POST":
                for name in body["labels"]:
                    if name not in self.labels[n]:
                        self.labels[n].append(name)
            return httpx.Response(200, json=[{"name": x} for x in self.labels[n]])

        m = re.fullmatch(r"/repos/o/r/issues/(\d+)/labels/(.+)", path)
        if m and method == "DELETE":
            n, name = int(m.group(1)), m.group(2).replace("%2D", "-")
            if name not in self.labels.get(n, []):
                return httpx.Response(404, json={"message": "Label does not exist"})
            self.labels[n].remove(name)
            return httpx.Response(200, json=[{"name": x} for x in self.labels[n]])

        m = re.fullmatch(r"/repos/o/r/issues/(\d+)", path)
        if m:
            n = int(m.group(1))
            if n > len(self.issues):
                return httpx.Response(404, json={"message": "Not Found"})
            issue = self.issues[n - 1]
            if method == "PATCH":
                issue["state"] = body["state"]
            return httpx.Response(200, json=self._issue(issue))
        return httpx.Response(500, json={"message": f"fake github: unhandled {method} {path}"})
