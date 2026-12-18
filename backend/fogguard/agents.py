"""Strands Agents (Amazon Bedrock) that explain decisions and plan the wait.

Three agents share deterministic tools bound to the current trip:
  * Monitor agent   - explains the connection risk and data freshness
  * Replan agent    - explains why a train is recommended and what the backup is
  * Concierge agent - turns the waiting time into a friendly plan, answers questions

The agents never pick trains or compute times themselves: they call the tools.
Set FOGGUARD_LLM=bedrock (with AWS credentials and Bedrock model access) to enable
them. Otherwise deterministic templates produce the same fields, so the app, tests
and replay always work offline.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os

from . import data_access as da
from . import risk as rk
from . import timeutil as tu

log = logging.getLogger("fogguard")
_TRIP: contextvars.ContextVar[dict] = contextvars.ContextVar("fogguard_trip")

MODEL_ID = os.environ.get("FOGGUARD_MODEL_ID", "us.amazon.nova-lite-v1:0")


def llm_enabled() -> bool:
    return os.environ.get("FOGGUARD_LLM", "off").lower() == "bedrock"


# ------------------------------------------------------------------ tools

def _tools():
    from strands import tool

    @tool
    def get_journey_state() -> str:
        """Return the passenger's journey: legs, inbound delay, visibility, cancellations, active plan and status."""
        t = _TRIP.get()
        return json.dumps({k: t[k] for k in ("legs", "world", "plan", "status", "clock", "passenger")})

    @tool
    def get_connection_risk() -> str:
        """Return the deterministic miss-risk estimate for the active plan: P(miss), ETA, cutoff, sigma, data age."""
        return json.dumps(_TRIP.get()["risk"])

    @tool
    def rank_alternatives() -> str:
        """Return all onward trains from the interchange with miss risk and decision labels (RECOMMEND/BACKUP/AVOID/...)."""
        return json.dumps(_TRIP.get()["alternatives"])

    @tool
    def plan_wait_time() -> str:
        """Return the Delay Concierge's deterministic plan for the waiting time at the interchange (times, return-by deadline, tips)."""
        return json.dumps(_TRIP.get()["itinerary"])

    @tool
    def station_facilities() -> str:
        """Return the (illustrative) facilities in and near the interchange station with walking times."""
        return json.dumps(da.station_guide(_TRIP.get()["interchange"]))

    return get_journey_state, get_connection_risk, rank_alternatives, plan_wait_time, station_facilities


_agents: dict = {}

RULES = ("Use only facts returned by your tools. Never invent train times, probabilities, platforms, fares or seat "
         "availability. Never claim to book or cancel tickets: the passenger decides. Be brief, warm and concrete. "
         "Times are IST in HH:MM.")


def _agent(name: str):
    if name in _agents:
        return _agents[name]
    from strands import Agent
    from strands.models import BedrockModel
    state, risk_t, rank_t, wait_t, fac_t = _tools()
    model = BedrockModel(model_id=MODEL_ID, region_name=os.environ.get("AWS_REGION", "us-east-1"),
                         temperature=0.2, max_tokens=400)
    spec = {
        "monitor": ("You are FogGuard's Monitor agent. Explain the passenger's connection risk and how fresh the data is. " + RULES,
                    [state, risk_t]),
        "replan": ("You are FogGuard's Replan agent. Explain which onward train is recommended, why, and the backup. " + RULES,
                   [state, risk_t, rank_t]),
        "concierge": ("You are FogGuard's Delay Concierge. Help the passenger use their waiting time at the interchange "
                      "safely and comfortably, respecting the return-by deadline from plan_wait_time. " + RULES,
                      [state, wait_t, fac_t, rank_t]),
    }[name]
    _agents[name] = Agent(model=model, system_prompt=spec[0], tools=spec[1], callback_handler=None, name=name)
    return _agents[name]


def _ask(name: str, trip: dict, prompt: str) -> str:
    token = _TRIP.set(trip)
    try:
        agent = _agent(name)
        agent.messages.clear()  # stateless per call; state lives in DynamoDB
        return str(agent(prompt)).strip()
    finally:
        _TRIP.reset(token)


# ------------------------------------------------------------------ templates

def _monitor_text(trip: dict) -> str:
    r, w = trip["risk"], trip["world"]
    vis = w["visibility_m"]
    fog = f"{rk.fog_level(vis)} fog ({vis:.0f} m visibility)" if vis is not None else "no weather report yet"
    if trip["status"] == "no_option":
        return trip["plan"]["reason"]
    return (f"Inbound ETA at {da.station_name(trip['interchange'])} is {tu.hhmm(r['eta'])} "
            f"(±{r['sigma_min']:.0f} min, last train report {r['data_age_min']:.0f} min old, {fog}). "
            f"Miss risk for {trip['plan']['train_id']}: {rk.fmt_pct(r['p_miss'])}.")


def _replan_text(trip: dict) -> str:
    plan = trip["plan"]
    row = next((a for a in trip["alternatives"] if a["train_id"] == plan["train_id"]), None)
    if not row or trip["status"] == "no_option":
        return plan["reason"]
    txt = (f"Recommend {row['name']} at {tu.hhmm(row['dep'])}, arriving {tu.hhmm(row['arr'])} "
           f"(miss risk {rk.fmt_pct(row['p_miss'] or 0)}). {plan['reason']}")
    if plan.get("backup_train_id"):
        b = next(a for a in trip["alternatives"] if a["train_id"] == plan["backup_train_id"])
        txt += f" Backup: {b['name']} at {tu.hhmm(b['dep'])}."
    return txt + " Ticket availability still needs checking."


def _concierge_text(trip: dict) -> str:
    it = trip.get("itinerary")
    if not it:
        return ""
    first = it["items"][0]
    return (f"You have about {tu.fmt_duration(it['free_min'])} free at {it['station_name']}. "
            f"Suggested: {first['title'].lower()} from {first['start']}. Be back by {it['return_by']}.")


def narrate(trip: dict) -> dict:
    out = {"monitor": _monitor_text(trip), "replan": _replan_text(trip), "concierge": _concierge_text(trip),
           "source": "template"}
    if not llm_enabled():
        return out
    try:
        out["monitor"] = _ask("monitor", trip, "In two sentences, explain the current connection risk to the passenger.")
        out["replan"] = _ask("replan", trip, "In two sentences, tell the passenger what to do now and why, with the backup.")
        if trip.get("itinerary"):
            out["concierge"] = _ask("concierge", trip, "In three short sentences, suggest how to spend the waiting time.")
        out["source"] = f"bedrock:{MODEL_ID}"
    except Exception as e:  # LLM is optional: keep the deterministic text
        log.warning("Bedrock narration failed, using templates: %s", e)
        out["source"] = "template (bedrock unavailable)"
    return out


def ask_concierge(trip: dict, question: str) -> dict:
    """Free-form passenger question answered by the Concierge agent (or a template)."""
    question = (question or "").strip()[:500]
    if llm_enabled():
        try:
            return {"answer": _ask("concierge", trip, question), "source": f"bedrock:{MODEL_ID}"}
        except Exception as e:
            log.warning("Concierge agent failed: %s", e)
    it = trip.get("itinerary")
    if not it:
        return {"answer": _replan_text(trip), "source": "template"}
    steps = "; ".join(f"{i['start']} {i['title']}" for i in it["items"])
    return {"answer": f"{_concierge_text(trip)} Plan: {steps}. " + " ".join(it["tips"][:2]), "source": "template"}
