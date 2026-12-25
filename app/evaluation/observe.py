"""Ground truth: what the real systems actually contain after a trial, read directly (not through
any contract and not from anything a setup reports about itself)."""
from dataclasses import dataclass

from app.world import github_world
from app.world.db import connect


@dataclass
class Observation:
    reservations_held: int
    charges: int
    net_charged: int      # money still taken, in cents
    emails: int
    issues_total: int
    issues_open: int
    issue_comments: int

    def active_effects(self) -> list[str]:
        out = []
        if self.reservations_held:
            out.append("stock still held")
        if self.net_charged > 0:
            out.append("money still taken")
        if self.emails:
            out.append("email sent")
        if self.issues_open:
            out.append("ticket still open")
        return out

    def duplicates(self) -> list[str]:
        out = []
        if self.charges > 1:
            out.append(f"{self.charges} charges")
        if self.emails > 1:
            out.append(f"{self.emails} emails")
        if self.issues_total > 1:
            out.append(f"{self.issues_total} tickets")
        return out

    def is_complete(self, amount_cents: int) -> bool:
        return (self.reservations_held == 1 and self.charges == 1 and self.net_charged == amount_cents
                and self.emails == 1 and self.issues_total == 1 and self.issues_open == 1)


def observe(order_ref: str, marker: str) -> Observation:
    with connect() as conn:
        res = conn.execute("SELECT count(*) FILTER (WHERE status='held') AS held FROM world.reservations "
                           "WHERE order_ref=%s", (order_ref,)).fetchone()
        chg = conn.execute("SELECT count(*) AS n, coalesce(sum(amount - refunded_amount), 0) AS net "
                           "FROM world.charges WHERE order_ref=%s", (order_ref,)).fetchone()
        mail = conn.execute("SELECT count(*) AS n FROM world.emails WHERE order_ref=%s", (order_ref,)).fetchone()
    http, repo = github_world._http()
    items = http.get(f"/repos/{repo}/issues", params={"state": "all", "per_page": 100}).json()
    tag = f"<!-- undoable:{marker} -->"
    mine = [i for i in items if tag in (i.get("body") or "")]
    return Observation(reservations_held=res["held"], charges=chg["n"], net_charged=int(chg["net"]), emails=mail["n"],
                       issues_total=len(mine), issues_open=sum(1 for i in mine if i["state"] == "open"),
                       issue_comments=sum(i.get("comments", 0) for i in mine))
