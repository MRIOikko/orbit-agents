"""REU Scanner: pulls active NSF "REU Site" awards from the official NSF Awards API and ranks them for you.

Why the Awards API: it's NSF's public, documented API. The REU directory page
(nsf.gov/funding/initiatives/reu/search) disallows automated access in robots.txt.
Awards don't carry deadlines, so each result links to the site URL found in the abstract
(when present) and the NSF award page.
"""
import json
import re
import urllib.parse
import urllib.request
from datetime import date

from app.llm import LLM, parse_json
from app.profile import profile_text
from app.store import Store

AGENT = "reu-scanner"
API = "https://api.nsf.gov/services/v1/awards.json"
FIELDS = "id,title,awardeeName,awardeeCity,awardeeStateCode,startDate,expDate,abstractText,fundProgramName"
PAGE = 25  # API maximum
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")


def fetch_page(offset: int, exp_after: str) -> list[dict]:
    q = urllib.parse.urlencode(
        {"keyword": '"REU Site"', "printFields": FIELDS, "rpp": PAGE, "offset": offset, "expDateStart": exp_after}
    )
    req = urllib.request.Request(f"{API}?{q}", headers={"User-Agent": "orbit-agents/0.1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)
    return data.get("response", {}).get("award", [])


def fetch_reu_sites(fetch=fetch_page, max_pages: int = 60) -> list[dict]:
    """All REU Site awards still active today. Offsets are 1-based per the API docs."""
    exp_after = date.today().strftime("%m/%d/%Y")
    seen, sites = set(), []
    for page in range(max_pages):
        awards = fetch(1 + page * PAGE, exp_after)
        for a in awards:
            if a["id"] in seen or "reu site" not in a.get("title", "").lower():
                continue
            seen.add(a["id"])
            sites.append(to_opportunity(a))
        if len(awards) < PAGE:
            break
    return sites


def to_opportunity(a: dict) -> dict:
    abstract = a.get("abstractText", "")
    urls = [u.rstrip(".,;") for u in URL_RE.findall(abstract)]
    title = re.sub(r"^.*?REU Site:\s*", "", a["title"], flags=re.I)
    return {
        "id": f"nsf-{a['id']}",
        "kind": "reu",
        "title": title,
        "org": a.get("awardeeName", ""),
        "location": f"{a.get('awardeeCity', '').title()}, {a.get('awardeeStateCode', '')}",
        "url": urls[0] if urls else f"https://www.nsf.gov/awardsearch/showAward?AWD_ID={a['id']}",
        "description": abstract,
        "source": f"https://www.nsf.gov/awardsearch/showAward?AWD_ID={a['id']}",
    }


def keyword_score(site: dict, interests: list[str]) -> float:
    text = (site["title"] + " " + site["description"]).lower()
    hits = sum(1 for kw in interests if kw.lower() in text)
    return round(100 * hits / max(len(interests), 1), 1)


RANK_SYSTEM = (
    "You rank NSF REU sites for one student. Score each site 0-100 for fit: research area match with the "
    "student's interests and skills, whether a first/second-year student is plausibly competitive, and "
    "eligibility. Reply with ONLY a JSON object: "
    '{"sites": [{"id": "...", "score": 0-100, "reason": "one sentence, specific to this student"}]}.'
)


def llm_rank(llm: LLM, profile: dict, sites: list[dict], batch: int = 15) -> dict[str, dict]:
    out = {}
    for i in range(0, len(sites), batch):
        chunk = [
            {"id": s["id"], "title": s["title"], "org": s["org"], "abstract": s["description"][:1200]}
            for s in sites[i : i + batch]
        ]
        prompt = f"STUDENT:\n{profile_text(profile)}\n\nSITES:\n{json.dumps(chunk)}"
        reply = parse_json(llm.complete(RANK_SYSTEM, prompt))
        for r in reply.get("sites", []) if isinstance(reply, dict) else reply:
            if isinstance(r, dict) and "id" in r:
                out[r["id"]] = r
    return out


def run(store: Store, llm: LLM, profile: dict, fetch=fetch_page, shortlist: int = 45) -> int:
    run_id = store.start_run(AGENT, "Scan NSF REU Sites")
    try:
        store.log(AGENT, "Fetching active REU Site awards from the NSF Awards API")
        sites = fetch_reu_sites(fetch)
        store.log(AGENT, f"Found {len(sites)} active REU Sites")
        interests = profile.get("keywords", [])
        for s in sites:
            s["score"] = keyword_score(s, interests)
            s["reason"] = "Keyword match only (no model ranking)"
        sites.sort(key=lambda s: s["score"], reverse=True)

        ranked = 0
        if llm.enabled and sites:
            top = sites[:shortlist]
            store.log(AGENT, f"Ranking top {len(top)} with {llm.name}:{llm.model}")
            try:
                scores = llm_rank(llm, profile, top)
                for s in top:
                    if s["id"] in scores:
                        s["score"] = float(scores[s["id"]].get("score", s["score"]))
                        s["reason"] = scores[s["id"]].get("reason", "")
                        ranked += 1
            except Exception as e:  # any model problem (auth, network, bad JSON) keeps keyword results
                store.log(AGENT, f"Model ranking failed, keeping keyword scores: {e}")

        for s in sites:
            store.upsert_opportunity(s)
        summary = f"{len(sites)} REU Sites saved, {ranked} ranked by model"
        store.finish_run(run_id, "done", summary)
        store.log(AGENT, summary)
    except Exception as e:  # surface any failure on the Tasks tab
        store.finish_run(run_id, "failed", str(e))
        store.log(AGENT, f"Run failed: {e}")
        raise
    return run_id
