"""Agents you create. Given a task, an agent either answers it or splits it into subtasks,
spawns subagents for them (within its depth and budget limits), and combines their results.

Agents only think and write. They have no tools that act in the outside world, so nothing is sent,
bought or submitted on your behalf.
"""
from app.llm import LLM, for_spec, parse_json
from app.store import MAX_CHILDREN, MAX_DEPTH, BudgetError, Store

SYSTEM = """You are {name}, an agent in the user's personal agent network.
Your role: {role}
{instructions}

You can either do the task yourself, or split it into up to {max_sub} subtasks that subagents will do for you
(only split when the parts are genuinely independent; otherwise answer directly).
Reply with ONLY a JSON object:
{{"result": "your answer, or a short plan if you split", "subtasks": [{{"name": "short agent name", "role": "what this subagent is for", "task": "the exact subtask"}}]}}
Use "subtasks": [] when you answer directly."""

COMBINE = """You are {name}. Your subagents finished their parts of your task. Combine their results into one
final answer to the original task. Reply with ONLY a JSON object: {{"result": "..."}}"""


def _ask(store: Store, agent: dict, llm: LLM, system: str, prompt: str) -> dict:
    store.charge(agent["id"])
    reply = parse_json(llm.complete(system, prompt))
    return reply if isinstance(reply, dict) else {"result": str(reply)}


def run(store: Store, default_llm: LLM, aid: str, task: str) -> str:
    agent = store.agent(aid)
    if not agent:
        raise KeyError(aid)
    run_id = store.start_run(aid, f"Task: {task[:80]}")
    try:
        llm = for_spec(agent["model"], default_llm)
        if not llm.enabled:
            raise RuntimeError("This agent needs a model. Choose one in Settings or on the agent.")
        left = agent["budget"] - agent["used"]
        existing = {c["name"]: c for c in store.children(aid)}
        can_split = agent["depth"] < MAX_DEPTH and left >= 3
        max_sub = max(0, min(4, MAX_CHILDREN - len(existing), left - 2)) if can_split else 0
        system = SYSTEM.format(name=agent["name"], role=agent["role"] or "general helper",
                               instructions=agent["instructions"] or "", max_sub=max_sub)
        reply = _ask(store, agent, llm, system, task)
        subtasks = [t for t in (reply.get("subtasks") or []) if isinstance(t, dict) and t.get("task")][:max_sub]

        if not subtasks:
            result = str(reply.get("result", ""))
        else:
            store.log(aid, f"Split into {len(subtasks)} subtasks")
            share = max(1, (agent["budget"] - store.agent(aid)["used"] - 1) // len(subtasks))  # keep 1 call to combine
            parts = []
            for t in subtasks:
                name = str(t.get("name") or "Subagent")[:60]
                try:
                    child = existing.get(name)
                    if not child:
                        child = store.spawn(aid, name, str(t.get("role", "")), "", agent["model"], share)  # inherits the model
                        store.log(aid, f"Spawned subagent {name}")
                    parts.append(f"## {name}\n{run(store, default_llm, child['id'], str(t['task']))}")
                except Exception as e:  # one failed subagent shouldn't sink the whole task
                    parts.append(f"## {name}\n(not done: {e})")
            joined = "\n\n".join(parts)
            try:
                combined = _ask(store, agent, llm, COMBINE.format(name=agent["name"]),
                                f"ORIGINAL TASK:\n{task}\n\nSUBAGENT RESULTS:\n{joined}")
                result = str(combined.get("result", ""))
            except BudgetError:  # keep the subagents' work even if the final combine call can't run
                result = f"(Out of budget to combine; subagent results below.)\n\n{joined}"
        store.finish_run(run_id, "done", result)
        store.log(aid, "Finished task")
        return result
    except Exception as e:
        store.finish_run(run_id, "failed", str(e))
        store.log(aid, f"Task failed: {e}")
        raise
