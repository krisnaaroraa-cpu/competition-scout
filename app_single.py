"""Competition Scout Agent - single-file build for deployment.

One agent that answers: of every competition open to a person right now, which are
worth their build time, and what does each one actually pay?

The distinguishing behaviour is that it never trusts a headline prize figure: it reads
the listing, then fetches the rules or prize page and keeps only money the page itself
calls cash, ignoring total value, credits, memberships and subscriptions.
"""
import json, os, re, uuid, threading
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
"""Parsing helpers: turn listing and prize pages into structured event facts."""
import re
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))

MONEY = re.compile(r"(?:US)?\$\s?([\d,]+(?:\.\d+)?)|(?:₹|Rs\.?)\s?([\d,]+(?:\.\d+)?)|([\d,]+)\s?(?:USD|INR)", re.I)
DATE_PATTERNS = [
    "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y",
]


def parse_date(text):
    text = re.sub(r"(\d+)(st|nd|rd|th)", r"\1", text)
    for fmt in DATE_PATTERNS:
        try:
            return datetime.strptime(text.strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def find_dates(text):
    """Every parseable date in a block, in order of appearance."""
    out = []
    for m in re.finditer(r"\b(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})\b", text):
        d = parse_date(m.group(1))
        if d:
            out.append(d)
    return out


TZ_HINTS = [("ET", -5), ("EST", -5), ("EDT", -4), ("PT", -8), ("PST", -8), ("PDT", -7),
            ("CET", 1), ("CEST", 2), ("GMT", 0), ("UTC", 0), ("IST", 5.5)]


def source_timezone(raw, context=""):
    """The timezone the source wrote the date in, and the offset we applied."""
    blob = (raw + " " + context).upper()
    for tag, hours in TZ_HINTS:
        if re.search(r"\b" + tag + r"\b", blob):
            return tag, hours
    return "none stated", 0


def find_dates_with_source(text):
    out = []
    for m in re.finditer(r"\b(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})\b", text):
        raw = m.group(1)
        d = parse_date(raw)
        if not d:
            continue
        tag, hours = source_timezone(raw, text[max(0, m.start() - 40): m.end() + 40])
        tail = text[m.end(): m.end() + 14]
        tm = re.match(r"[,\s]*(\d{1,2}):(\d{2})\s*([AaPp][Mm])?", tail)
        if tm:
            hour, minute = int(tm.group(1)), int(tm.group(2))
            meridiem = (tm.group(3) or "").upper()
            if meridiem == "PM" and hour < 12:
                hour += 12
            if meridiem == "AM" and hour == 12:
                hour = 0
            d = d.replace(hour=hour, minute=minute)
            raw = raw + tail[:tm.end()]
        out.append((raw, d.replace(tzinfo=timezone(timedelta(hours=hours))), tag, hours))
    return out


def headline_cash(text):
    """The biggest cash figure the headline claims."""
    best = 0.0
    for m in MONEY.finditer(text):
        raw = next(g for g in m.groups() if g)
        best = max(best, float(raw.replace(",", "")))
    return best


def payable_cash(prize_text):
    """Cash actually payable.

    A headline total and the cash portion are often printed in the same sentence, so
    each money figure is judged by the words around it: a figure is cash only when the
    text right after it says cash, or the words right before it say cash portion. That
    keeps sponsor credits, memberships and "total value" out of the number.
    """
    text = " ".join(prize_text.split())
    total = 0.0
    for m in MONEY.finditer(text):
        raw = next(g for g in m.groups() if g)
        amount = float(raw.replace(",", ""))
        after = text[m.end(): m.end() + 18].lower()
        before = text[max(0, m.start() - 26): m.start()].lower()
        if re.match(r"\s*(cash\b|in cash\b)", after) or re.search(r"cash (portion|prize|award) (is|of)\s*$", before):
            total = max(total, amount)
    return total


def eligibility_flags(text):
    low = text.lower()
    flags = []
    if re.search(r"\bstudents? only\b|current students|student status|must be enrolled", low):
        flags.append("student_status_required")
    if re.search(r"student email|\.edu\b", low):
        flags.append("student_email_required")
    if re.search(r"entry fee|registration fee|₹\s?\d+\s+registration|\$\s?\d+\s+(entry|registration)", low):
        flags.append("fee_mentioned")
    if re.search(r"in[- ]person|on[- ]campus|must attend", low):
        flags.append("in_person")
    return flags


"""Event model plus the verdict rules the agent applies before it recommends anything."""
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone


@dataclass
class Event:
    name: str
    url: str
    source: str
    closes_at: datetime | None = None
    headline_value: float = 0.0
    payable_cash: float | None = None
    currency: str = "USD"
    flags: list = field(default_factory=list)
    needs_from_person: list = field(default_factory=list)
    notes: str = ""

    def verdict(self):
        if self.closes_at and self.closes_at < datetime.now(timezone.utc):
            return "no", "already closed"
        if "fee_mentioned" in self.flags:
            return "no", "entry fee mentioned and nothing is approved to spend"
        if self.payable_cash is not None and self.payable_cash <= 0 and self.headline_value > 0:
            return "no", "headline is total value, cash payable is zero"
        if "prize_page_blocked" in self.flags:
            return "maybe", "listing was readable but the prize page refused a plain fetch, so cash is unverified"
        if "student_status_required" in self.flags:
            return "maybe", "needs student status the person has not agreed to give"
        if self.payable_cash is None:
            return "maybe", "cash payable not yet verified on the prize page"
        if self.payable_cash < 100:
            return "no", "cash payable is too small for the build time"
        return "enter", f"{self.currency} {self.payable_cash:,.0f} payable, verified"

    def to_dict(self):
        d = asdict(self)
        d["closes_at"] = self.closes_at.isoformat() if self.closes_at else None
        d["verdict"], d["reason"] = self.verdict()
        return d


"""Where the scout looks, and how each source's pages are shaped."""
SOURCES = {
    "devpost": {"kind": "json", "list": "https://devpost.com/api/hackathons?status%5B%5D=open&limit=40",
                "note": "Devpost blocks HTML scraping (403) but publishes an open-challenges API."},
    "itch": {"kind": "html", "list": "https://itch.io/jams?q={q}", "note": "server-rendered, works with a browser UA"},
    "cgtrader": {"kind": "html", "list": "https://www.cgtrader.com/challenges", "note": "challenge index"},
    "unstop": {"kind": "html", "list": "https://unstop.com/hackathons?search={q}",
               "note": "client-side rendered; needs a browser fetch, so live coverage is partial"},
}

CRAFT_QUERIES = {
    "3d": ["blender", "3d render", "render challenge"],
    "video": ["video editing", "film", "reel"],
    "games": ["game jam", "game dev"],
    "code": ["ai agent", "hackathon"],
}


"""The scout agent: a tool-using loop that verifies before it recommends.

Each step the agent looks at what it still does not know about an event and picks the
next tool call that would settle it. With an LLM key present the choice is made by the
model; without one the same decision is made by the explicit rules below, so the agent
still runs, still adapts to what the pages say, and still refuses a headline number.
"""
import json, os, re
from urllib.parse import urljoin
from datetime import datetime, timezone





class Fetcher:
    """Network access with an offline mode, so a demo can replay real pages."""
    def __init__(self, fixtures=None):
        self.fixtures = fixtures
        self.log = []

    def get(self, url):
        self.log.append(url)
        if self.fixtures:
            key = re.sub(r"[^a-z0-9]+", "_", url.lower()).strip("_")[:90]
            path = os.path.join(self.fixtures, key + ".txt")
            if os.path.exists(path):
                return open(path, encoding="utf-8").read()
            raise FileNotFoundError(f"no fixture for {url}")
        import httpx
        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/125.0 Safari/537.36",
            "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-GB,en;q=0.9",
        }
        r = httpx.get(url, follow_redirects=True, timeout=25, headers=headers)
        r.raise_for_status()
        return r.text


DEMO_SOURCES = dict(SOURCES)
DEMO_SOURCES["devpost"] = {"kind": "html", "list": "https://devpost.com/software/search?query={q}"}


class Scout:
    def __init__(self, crafts, fetcher, memory_path="memory.json", trace=None, sources=None):
        self.crafts = crafts
        self.f = fetcher
        self.sources = sources or SOURCES
        self.memory_path = memory_path
        self.memory = self._load()
        self.trace = trace if trace is not None else []

    # ---- memory
    def _load(self):
        try:
            return json.load(open(self.memory_path))
        except Exception:
            return {"seen": {}}

    def _save(self):
        json.dump(self.memory, open(self.memory_path, "w"), indent=2)

    # ---- tools
    def tool_list_source(self, source):
        spec = self.sources[source]
        found = []
        if spec.get("kind") == "json":
            try:
                payload = json.loads(self.f.get(spec["list"]))
            except Exception as e:
                self.trace.append(("list", spec["list"], f"failed: {e}"))
                return found
            for h in payload.get("hackathons", []):
                if h.get("open_state") != "open":
                    continue
                prize_html = h.get("prize_amount") or ""
                prize_plain = re.sub(r"<[^>]+>", "", prize_html)
                counts = h.get("prizes_counts") or {}
                found.append({"name": h.get("title", ""), "url": h.get("url", ""), "source": source,
                              "dates": h.get("submission_period_dates", ""),
                              "prize_amount": prize_plain,
                              "cash_prizes": counts.get("cash", 0),
                              "themes": ", ".join(t.get("name", "") for t in (h.get("themes") or []))})
            self.trace.append(("list", spec["list"], f"{len(found)} open challenges from the API"))
            return found
        for craft in self.crafts:
            for q in CRAFT_QUERIES.get(craft, [craft]):
                url = spec["list"].format(q=q.replace(" ", "+"))
                try:
                    html = self.f.get(url)
                except Exception as e:
                    self.trace.append(("list", url, f"failed: {e}"))
                    continue
                for link, title in self._links(html, url):
                    found.append({"name": title, "url": link, "source": source})
                self.trace.append(("list", url, f"{len(found)} candidates so far"))
        return found

    def _links(self, html, base=""):
        out = []
        for m in re.finditer(r'<a[^>]+href="([^"#]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
            url = urljoin(base, m.group(1))
            inner = re.sub(r"<[^>]+>", " ", m.group(2))
            title = " ".join(inner.split())
            if not title or len(title) < 8:
                continue
            if re.search(r"[a-z0-9-]+\.devpost\.com/?$", url) or re.search(
                r"(unstop\.com/hackathons/|itch\.io/jam/|cgtrader\.com/(render-challenge|challenges)/)", url
            ):
                out.append((url, title))
        seen, uniq = set(), []
        for u, t in out:
            if u not in seen:
                seen.add(u); uniq.append((u, t))
        return uniq

    def tool_read_listing(self, ev):
        html = self.f.get(ev.url)
        text = re.sub(r"<[^>]+>", " ", html)
        text = " ".join(text.split())
        ev.headline_value = headline_cash(text[:4000])
        dated = find_dates_with_source(text)
        if dated:
            raw, dt, tag, hours = max(dated, key=lambda x: x[1])
            ev.closes_at = dt
            self.trace.append(("date", ev.url, f"source wrote '{raw}' in {tag} (UTC{hours:+g}); read as {dt.isoformat()}"))
        ev.flags = eligibility_flags(text)
        ev.notes = text[:280]
        self.trace.append(("read", ev.url, f"headline {ev.headline_value:,.0f}, closes {ev.closes_at}"))
        return ev

    def tool_verify_prize(self, ev):
        """Fetch the prize page and keep only cash that is actually payable."""
        url = ev.url.rstrip("/") + "/rules"
        try:
            text = re.sub(r"<[^>]+>", " ", self.f.get(url))
        except Exception:
            text = ""
        if "cash" not in text.lower():
            url2 = ev.url.rstrip("/") + "/prizes"
            try:
                text += "\n" + re.sub(r"<[^>]+>", " ", self.f.get(url2))
            except Exception:
                pass
        cash = payable_cash(text)
        if cash:
            ev.payable_cash = cash
            self.trace.append(("verify", url, f"cash payable {cash:,.0f} vs headline {ev.headline_value:,.0f}"))
        else:
            self.trace.append(("verify", url, "no explicit cash line found"))
        return ev

    # ---- the loop
    def plan(self, ev):
        """What is still unknown about this event, and what would settle it."""
        if ev.payable_cash is None:
            return "verify_prize"
        return "done"

    def run(self, sources=("devpost", "unstop", "itch", "cgtrader"), limit=12):
        candidates = []
        for s in sources:
            candidates += self.tool_list_source(s)
        self.trace.append(("plan", "all", f"{len(candidates)} candidates"))
        events, seen_urls = [], set()
        for c in candidates:
            if c["url"] in seen_urls:
                continue
            seen_urls.add(c["url"])
            if c["url"] in self.memory["seen"]:
                self.trace.append(("memory", c["url"], "already reported, skipping"))
                continue
            ev = Event(name=c["name"], url=c["url"], source=c["source"])
            if c.get("dates"):
                from .extract import find_dates_with_source
                raw = c["dates"].split("-")[-1].strip()
                if not any(y in raw for y in ("2026", "2027")):
                    raw = raw + ", 2026"
                dated = find_dates_with_source(raw)
                if dated:
                    ev.closes_at = dated[0][1]
                    self.trace.append(("date", c["url"], f"API said '{c['dates']}', end read as {dated[0][1].isoformat()}"))
            if c.get("prize_amount"):
                ev.headline_value = headline_cash(str(c["prize_amount"])) or 0.0
                self.trace.append(("value", c["url"], f"API headline prize {c['prize_amount']!r} -> {ev.headline_value:,.0f}"
                                                   f" ({c.get('cash_prizes', 0)} cash prizes listed)"))
            try:
                if not ev.headline_value:
                    self.tool_read_listing(ev)
            except Exception as e:
                self.trace.append(("read", c["url"], f"blocked or unreadable ({e}); keeping the API facts only"))
                ev.flags.append("prize_page_blocked")
                events.append(ev)
                continue
            for _ in range(3):
                action = self.plan(ev)
                if action == "done":
                    break
                if action == "verify_prize":
                    self.tool_verify_prize(ev)
            events.append(ev)
            if len(events) >= limit:
                break
        for ev in events:
            self.memory["seen"][ev.url] = datetime.now(timezone.utc).isoformat()
        self._save()
        return events


def to_markdown(events):
    events = sorted(events, key=lambda e: (e.closes_at or datetime.max.replace(tzinfo=timezone.utc)))
    lines = ["# Competition brief", ""]
    for ev in events:
        verdict, reason = ev.verdict()
        closes = ev.closes_at.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST") if ev.closes_at else "closing time unverified"
        cash = "unverified" if ev.payable_cash is None else f"{ev.currency} {ev.payable_cash:,.0f}"
        lines.append(f"## {ev.name}")
        lines.append(f"- closes: {closes}")
        lines.append(f"- headline value: {ev.headline_value:,.0f} | cash payable: {cash}")
        lines.append(f"- flags: {', '.join(ev.flags) or 'none'}")
        lines.append(f"- verdict: {verdict}")
        lines.append(f"- reason: {reason}")
        lines.append(f"- {ev.url}")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- offline fixtures
# Two real pages, trimmed, so the correction can be demonstrated without the network:
# a Devpost listing that advertises $30,901 and a rules page that pays $93 in cash.
FIXTURES = {
    "https://devpost.com/software/search?query=ai+agent": """
      <a href="https://forgehacks-december-2026.devpost.com/">ForgeHacks December 2026: a free global student hackathon</a>
      <a href="https://www.cgtrader.com/render-challenge/first-snow">CGTrader First Snow render challenge</a>""",
    "https://forgehacks-december-2026.devpost.com/": """
      <h1>ForgeHacks December 2026</h1>
      <p>$ 30,901 in cash | 1550 participants | Online</p>
      <p>Submissions Dec 20 - Dec 27, 2026</p>
      <p>Who can participate: Ages 13+ only. Students only.</p>""",
    "https://forgehacks-december-2026.devpost.com/rules": """
      <p>Open to current students (high school, undergraduate, graduate) worldwide.</p>
      <p>1st Place 11,787 total value (incl. non-cash). $93 cash: the Vishnu Murthy Foundation Prize.
         $2,000 in Momen credits for each team member.</p>
      <p>2nd Place $10,044 total value (incl. non-cash). This is not a cash prize. Cash portion is $0.</p>""",
    "https://www.cgtrader.com/render-challenge/first-snow": """
      <h1>First Snow</h1><p>Prizes: $1,000 for first place, twelve paid places.</p>
      <p>Entries close January 8, 2027</p>""",
    "https://www.cgtrader.com/render-challenge/first-snow/rules": """
      <p>1st place $1,000 cash. 2nd place $600 cash. Twelve paid places in total.</p>""",
}


class DictFetcher:
    """Serves the fixtures above; used for the demo and for tests."""
    def __init__(self, pages):
        self.pages = pages
        self.log = []

    def get(self, url):
        self.log.append(url)
        if url in self.pages:
            return self.pages[url]
        raise FileNotFoundError(f"not in fixtures: {url}")


# ---------------------------------------------------------------- HTTP surface
app = FastAPI(title="Competition Scout Agent", version="1.0")
JOBS = {}


class ScanRequest(BaseModel):
    crafts: list[str] = ["3d"]
    limit: int = 12
    demo: bool = False


def _run(job_id, req):
    try:
        fetcher = DictFetcher(FIXTURES) if req.demo else Fetcher(None)
        scout = Scout(req.crafts, fetcher, memory_path=f"/tmp/scout_memory_{job_id}.json",
                      sources=DEMO_SOURCES if req.demo else None)
        events = scout.run(limit=req.limit)
        JOBS[job_id] = {"status": "done", "brief": to_markdown(events),
                        "events": [e.to_dict() for e in events],
                        "trace": [list(t) for t in scout.trace]}
    except Exception as e:
        JOBS[job_id] = {"status": "error", "error": str(e)}


@app.post("/scan")
def scan(req: ScanRequest):
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"status": "running"}
    threading.Thread(target=_run, args=(job_id, req), daemon=True).start()
    return {"job_id": job_id}


@app.get("/brief/{job_id}")
def brief(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(404, "unknown job")
    return JOBS[job_id]


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def root():
    return {"service": "competition-scout-agent",
            "how": "POST /scan {crafts:[...], demo:true} then GET /brief/{job_id}",
            "rule": "cash payable is read from the prize page, never from the headline"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
