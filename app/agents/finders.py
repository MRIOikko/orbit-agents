"""Internship Finder and Scholarship Finder: gather opportunities, rank them for you, save them to Outputs.

Internships come from the Simplify internship list (github.com/SimplifyJobs), a public JSON feed of live
postings that its community updates daily. Scholarships come from app/data/scholarships.json, a short list of
well-known national awards with links to their official pages. There's no free, open scholarship API, and
asking a model to "find scholarships" invents ones that don't exist, so the list is curated instead.

Like the REU Scanner, both only find and rank. Drafting happens in the appliers, and you submit.
"""
import json
import re
import urllib.request
from datetime import date, datetime, timezone

from app import config
from app.llm import LLM, parse_json
from app.profile import profile_text
from app.store import Store

INTERNSHIPS_URL = "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json"
SCHOLARSHIPS_FILE = config.BUNDLE / "app" / "data" / "scholarships.json"
SEASON_END = {"winter": 3, "spring": 5, "summer": 8, "fall": 12}
STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
             "OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR".split())
STATE_NAMES = {"alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
               "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
               "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska",
               "nevada", "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio",
               "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
               "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming", "puerto rico",
               "nyc", "sf", "south sf", "la", "dc", "washington dc", "remote"}  # the feed also uses these short forms
GRAD_ONLY = re.compile(r"\b(phd|ph\.d|master'?s|mba|graduate|postdoc|resident)\b", re.I)
EARLY = re.compile(r"freshm|sophomore|first[- ]year|second[- ]year|underclass|explore|\bstep\b|discovery|extern", re.I)


# ---- shared ranking ----
def keyword_score(text: str, keywords: list[str]) -> float:
    text = text.lower()
    hits = sum(1 for kw in keywords if kw.lower() in text)
    return round(100 * hits / max(len(keywords), 1), 1)


def rank_and_save(store: Store, agent: str, llm: LLM, profile: dict, items: list[dict], system: str,
                  shortlist: int = 45, keep: int | None = None) -> str:
    """Keyword-score everything, let the model rank the top of the list, then save. Returns a summary."""
    items.sort(key=lambda o: o["score"], reverse=True)
    ranked = 0
    if llm.enabled and items:
        top = items[:shortlist]
        store.log(agent, f"Ranking top {len(top)} with {llm.name}:{llm.model}")
        try:
            for i in range(0, len(top), 15):
                chunk = [{"id": o["id"], "title": o["title"], "org": o["org"], "details": o["description"][:800]}
                         for o in top[i:i + 15]]
                reply = parse_json(llm.complete(system, f"STUDENT:\n{profile_text(profile)}\n\nOPTIONS:\n{json.dumps(chunk)}"))
                scores = {r["id"]: r for r in (reply.get("items", []) if isinstance(reply, dict) else reply)
                          if isinstance(r, dict) and "id" in r}
                for o in top[i:i + 15]:
                    if o["id"] in scores:
                        o["score"] = float(scores[o["id"]].get("score", o["score"]))
                        o["reason"] = str(scores[o["id"]].get("reason", ""))
                        ranked += 1
        except Exception as e:  # any model problem keeps the keyword scores
            store.log(agent, f"Model ranking failed, keeping keyword scores: {e}")
        items.sort(key=lambda o: o["score"], reverse=True)
    saved = items[:keep] if keep else items
    for o in saved:
        store.upsert_opportunity(o)
    return f"{len(saved)} saved, {ranked} ranked by model"


def _run(store: Store, agent: str, title: str, work) -> int:
    run_id = store.start_run(agent, title)
    try:
        summary = work()
        store.finish_run(run_id, "done", summary)
        store.log(agent, summary)
    except Exception as e:
        store.finish_run(run_id, "failed", str(e))
        store.log(agent, f"Run failed: {e}")
        raise
    return run_id


# ---- internships ----
INTERNSHIP_AGENT = "internship-finder"
INTERNSHIP_SYSTEM = (
    "You rank internship postings for one student. Score each 0-100 for fit: match with the student's skills and "
    "interests, whether someone in the student's year is plausibly eligible and competitive (programs for first- "
    "and second-year students are a big plus for underclassmen), and location or citizenship limits. Reply with "
    'ONLY a JSON object: {"items": [{"id": "...", "score": 0-100, "reason": "one sentence, specific to this student"}]}.'
)


def fetch_internships(url: str = INTERNSHIPS_URL) -> list[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "orbit-agents"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def in_us(locations: list[str]) -> bool:
    return any(l.strip().rsplit(",", 1)[-1].strip() in STATES or l.strip().lower() in STATE_NAMES
               or re.search(r"\b(USA|United States)\b", l) for l in locations)


def upcoming(terms: list[str], posted: datetime, today: date) -> bool:
    """A listing is current if one of its terms hasn't ended yet. Undated listings count for 4 months."""
    for t in terms:
        m = re.match(r"(\w+)\s+(\d{4})", t)
        if m and m.group(1).lower() in SEASON_END:
            if (int(m.group(2)), SEASON_END[m.group(1).lower()]) >= (today.year, today.month):
                return True
    return not any(re.search(r"\d{4}", t) for t in terms) and (today - posted.date()).days <= 120


def to_internship(x: dict) -> dict:
    posted = datetime.fromtimestamp(x.get("date_posted") or 0, timezone.utc)
    url = str(x.get("url") or "")
    details = [f"Category: {x.get('category', '')}", f"Terms: {', '.join(x.get('terms') or [])}",
               f"Locations: {'; '.join(x.get('locations') or [])}", f"Degrees: {', '.join(x.get('degrees', []) or ['not stated'])}",
               f"Sponsorship: {x.get('sponsorship', '')}", f"Posted: {posted:%Y-%m-%d}",
               "Paste the full posting (Outputs > Add) before drafting, so the cover letter can match it."]
    return {"id": f"simplify-{x['id']}", "kind": "internship", "title": x["title"], "org": x.get("company_name", ""),
            "location": "; ".join((x.get("locations") or [])[:3]), "url": url if url.startswith(("https://", "http://")) else "", "description": "\n".join(details),
            "source": "simplify"}


def find_internships(listings: list[dict], profile: dict, today: date | None = None) -> list[dict]:
    today = today or date.today()
    status = str(profile.get("citizenship") or "").lower()
    citizen = "us citizen" in status or status == "citizen"
    needs_sponsor = bool(status) and not citizen and "permanent resident" not in status
    keywords = profile.get("keywords", []) + profile.get("interests", [])
    out = []
    for x in listings:
        try:
            x = {**x, "title": x.get("title") or "", "locations": x.get("locations") or [], "terms": x.get("terms") or [],
                 "date_posted": x.get("date_posted") or 0}
            sponsorship = str(x.get("sponsorship") or "").lower()
            if not x.get("id") or not x["title"] or not x.get("active") or not x.get("is_visible", True):
                continue
            if not in_us(x["locations"]):
                continue
            degrees = x.get("degrees") or []
            if (degrees and "Bachelor's" not in degrees) or GRAD_ONLY.search(x["title"]):
                continue
            if not citizen and "citizenship is required" in sponsorship:
                continue
            if needs_sponsor and "does not offer" in sponsorship:
                continue
            if not upcoming(x["terms"], datetime.fromtimestamp(x["date_posted"], timezone.utc), today):
                continue
            o = to_internship(x)
        except (TypeError, ValueError, AttributeError, OSError):
            continue  # skip a malformed listing rather than fail the whole scan
        early = EARLY.search(x["title"])
        o["score"] = min(100.0, keyword_score(f"{x['title']} {x.get('category', '')}", keywords) + (25 if early else 0))
        o["reason"] = "Keyword match only (no model ranking)" + ("; open to underclassmen" if early else "")
        o["posted"] = x["date_posted"]
        out.append(o)
    out.sort(key=lambda o: (o["score"], o["posted"]), reverse=True)
    return out


def run_internships(store: Store, llm: LLM, profile: dict, fetch=fetch_internships, keep: int = 60,
                    min_feed: int = 1000) -> int:
    def work():
        store.log(INTERNSHIP_AGENT, "Downloading the Simplify internship list")
        listings = fetch()
        found = find_internships(listings, profile)
        store.log(INTERNSHIP_AGENT, f"{len(found)} open US internships match the basics")
        # the model ranks everything that gets saved, so no keyword score outranks a model score
        summary = rank_and_save(store, INTERNSHIP_AGENT, llm, profile, found, INTERNSHIP_SYSTEM, shortlist=keep, keep=keep)
        removed = 0
        if found and len(listings) >= min_feed:  # never prune from an empty or broken download
            removed = store.prune_opportunities("simplify", [o["id"] for o in found])  # only drops closed listings
        return f"Internships: {summary}" + (f", {removed} closed or dropped listings removed" if removed else "")
    return _run(store, INTERNSHIP_AGENT, "Find internships", work)


# ---- scholarships ----
SCHOLARSHIP_AGENT = "scholarship-finder"
SCHOLARSHIP_SYSTEM = (
    "You rank scholarships for one student. Score each 0-100 for fit: is the student eligible now or soon (year, "
    "major, citizenship, school, background), how well their record matches what the award looks for, and how "
    "soon they could apply. If the student is clearly ineligible, score under 10 and say why. Reply with ONLY a "
    'JSON object: {"items": [{"id": "...", "score": 0-100, "reason": "one sentence, specific to this student"}]}.'
)


def load_scholarships(path=SCHOLARSHIPS_FILE) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["scholarships"]


def find_scholarships(entries: list[dict], profile: dict) -> list[dict]:
    school = str(profile.get("school", "")).lower()
    keywords = profile.get("keywords", []) + profile.get("interests", []) + profile.get("majors", [])
    out = []
    for e in entries:
        if e.get("school") and not any(alias in school for alias in e["school"]):
            continue  # school-specific awards only show for students there
        description = f"{e['who']}\n{e['what']}\nUsual deadline: {e.get('deadline') or 'see the site'}\n" \
                      "Rules and deadlines change every year, so check the official page."
        out.append({"id": f"sch-{e['id']}", "kind": "scholarship", "title": e["name"], "org": e["sponsor"],
                    "location": "", "url": e["url"], "description": description, "deadline": e.get("deadline", ""),
                    "score": keyword_score(f"{e['who']} {e['what']} {' '.join(e.get('tags', []))}", keywords),
                    "reason": "Keyword match only (no model ranking)", "source": "curated"})
    return out


def run_scholarships(store: Store, llm: LLM, profile: dict, entries=None) -> int:
    def work():
        found = find_scholarships(entries if entries is not None else load_scholarships(), profile)
        store.log(SCHOLARSHIP_AGENT, f"Checking {len(found)} scholarships against your profile")
        summary = rank_and_save(store, SCHOLARSHIP_AGENT, llm, profile, found, SCHOLARSHIP_SYSTEM)
        store.prune_opportunities("curated", [o["id"] for o in found])  # e.g. another school's awards after you switch
        return "Scholarships: " + summary
    return _run(store, SCHOLARSHIP_AGENT, "Find scholarships", work)
