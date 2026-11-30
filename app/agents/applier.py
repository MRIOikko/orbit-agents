"""Apply agents (REU, internship, scholarship). They DRAFT applications into the Review queue.

Nothing is ever submitted: you approve a draft, then submit it yourself on the program's site.
"""
from app.llm import LLM, parse_json
from app.profile import profile_text
from app.store import Store

APPLIERS = {
    "reu": "reu-applier",
    "internship": "internship-applier",
    "scholarship": "scholarship-applier",
}

SYSTEM = (
    "You help a student prepare an application packet. Write in the student's own voice, using ONLY facts from "
    "their profile and resume; never invent experience, grades, or awards. If the opportunity asks for something "
    "the profile doesn't cover, list it under missing_info instead of guessing. Reply with ONLY a JSON object: "
    '{"statement": "personal statement / cover letter, ~350-500 words", '
    '"short_answers": [{"question": "...", "answer": "..."}], '
    '"checklist": ["materials and steps to submit, e.g. transcript, 2 recommendation letters"], '
    '"missing_info": ["things the student must supply"]}'
)


def draft(store: Store, llm: LLM, profile: dict, opportunity_id: str) -> int:
    opp = store.opportunity(opportunity_id)
    if not opp:
        raise KeyError(opportunity_id)
    agent = APPLIERS[opp["kind"]]
    if not llm.enabled:
        raise RuntimeError("Drafting needs a model. Set LLM_PROVIDER.")
    run_id = store.start_run(agent, f"Draft: {opp['title']}")
    try:
        prompt = (
            f"STUDENT:\n{profile_text(profile)}\n\nOPPORTUNITY ({opp['kind']}):\n"
            f"Title: {opp['title']}\nOrganization: {opp['org']}\nURL: {opp['url']}\n"
            f"Description / prompts:\n{opp['description']}"
        )
        content = parse_json(llm.complete(SYSTEM, prompt))
        did = store.add_draft(agent, opportunity_id, content)
        store.finish_run(run_id, "done", f"Draft #{did} waiting for review")
        store.log(agent, f"Draft #{did} for '{opp['title']}' sent to Review")
        return did
    except Exception as e:
        store.finish_run(run_id, "failed", str(e))
        store.log(agent, f"Draft failed for '{opp['title']}': {e}")
        raise
