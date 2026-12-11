"""
Tests for agent screening: two LLM agents screen title & abstract records as
the two reviewers, a blind human calibration sample measures what the pair
would lose, and disagreements go to a human adjudicator.

Agents are simulated: the fake model decides from the paper title prefix.
  REL-  both include          IRR-  both exclude
  CON-  A excludes, B includes  UNS-  both unsure (counts as a joint inclusion)
  LOST- both exclude (the human calls these relevant: the pair's misses)
  MIX-  A excludes, B unsure (still a conflict; not in the default PREFIXES)
"""
import json
import os
import uuid

import pytest

PREFIXES = ["REL", "IRR", "CON", "UNS", "LOST"]


def _answer(decision, agent, title, criterion="EC1"):
    """The per-criterion answer an agent gives for a decision (evidence quotes the title)."""
    if decision == "include":
        return {"inclusion": {"status": "met", "evidence": title}, "exclusions": [],
                "reason": f"{agent} says include", "confidence": 80}
    if decision == "exclude":
        return {"inclusion": {"status": "not_met", "evidence": title},
                "exclusions": [{"criterion": criterion, "status": "met", "evidence": title,
                                "exception": "does_not_apply"}],
                "reason": f"{agent} says exclude", "confidence": 80}
    return {"inclusion": {"status": "unclear", "evidence": ""}, "exclusions": [],
            "reason": f"{agent} says unsure", "confidence": 40}


def _decide(agent, title):
    prefix = title.split("-")[0]
    table = {"REL": ("include", "include"), "IRR": ("exclude", "exclude"), "CON": ("exclude", "include"),
             "UNS": ("unsure", "unsure"), "LOST": ("exclude", "exclude"), "MIX": ("exclude", "unsure")}
    return table[prefix][0 if agent == "A" else 1]


@pytest.fixture
def agents(client, tmp_path, monkeypatch):
    import app as rsp_app
    monkeypatch.setattr(rsp_app, "AI_CONFIG_FILE", str(tmp_path / "ai_config.json"))
    with open(rsp_app.AI_CONFIG_FILE, "w", encoding="utf-8") as fh:
        json.dump({"enabled": False, "provider": "ollama", "endpoint": "http://localhost:11434", "model": "qwen",
                   "vendor": "ollama", "apiKey": "",
                   "profiles": {"ollama": {"provider": "ollama", "endpoint": "http://localhost:11434",
                                           "model": "qwen", "apiKey": ""},
                                "lmstudio": {"provider": "openai", "endpoint": "http://localhost:1234/v1",
                                             "model": "gemma", "apiKey": ""}}}, fh)
    monkeypatch.setattr(rsp_app, "_agent_spawn", lambda fn, *args: fn(*args))  # run jobs inline
    calls = []

    def fake_chat(cfg, system_prompt, user_prompt, timeout=60, schema=None, think=False, options=None):
        title = user_prompt.split("\n")[0].removeprefix("Title: ")
        if "re-checking your own exclusion" in system_prompt:
            calls.append(("check:" + cfg["model"], title, think))
            verdict = "exception_applies" if title.startswith("LOST") else "exclusion_stands"
            return json.dumps({"verdict": verdict, "reason": f"check says {verdict}"})
        if "Researcher C" in system_prompt:
            calls.append(("C:" + cfg["model"], title, think))
            excluded = title.startswith("IRR") or title.startswith("REL-1")
            return json.dumps(_answer("exclude" if excluded else "include", "C", title))
        agent = "A" if "Researcher A" in system_prompt else "B"
        calls.append((agent, title))
        return json.dumps(_answer(_decide(agent, title), agent, title))

    monkeypatch.setattr(rsp_app, "_ai_chat", fake_chat)
    resp = client.post("/api/agents/config", json={"A": {"vendor": "ollama", "model": "qwen"},
                                                   "B": {"vendor": "lmstudio", "model": "gemma"}})
    assert resp.status_code == 200, resp.get_json()
    return rsp_app, calls


def _make_run(rsp_app, per_prefix=2, prefixes=PREFIXES, decisions=None):
    run_id = str(uuid.uuid4())
    docs = [{"title": f"{p}-{i} paper", "doi": f"10.1/{p.lower()}{i}", "abstract": f"Abstract of {p}-{i}",
             "year": 2021} for p in prefixes for i in range(per_prefix)]
    os.makedirs(rsp_app.ADHOC_RESULTS_DIR, exist_ok=True)
    with open(os.path.join(rsp_app.ADHOC_RESULTS_DIR, f"{run_id}.json"), "w", encoding="utf-8") as fh:
        json.dump({"runId": run_id, "query": "agile AND certification", "docs": docs,
                   "filters": {"includeTerms": ["agile"]}, "screeningDecisions": decisions or {}}, fh)
    return run_id


def _run(rsp_app, run_id):
    with open(os.path.join(rsp_app.ADHOC_RESULTS_DIR, f"{run_id}.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _base(run_id):
    return f"/api/results/run/adhoc/{run_id}"


def test_agent_settings_survive_ai_assistant_save(client, agents):
    rsp_app, _ = agents
    data = client.get("/api/agents/config").get_json()
    assert data["agents"]["A"]["model"] == "qwen" and data["agents"]["B"]["vendor"] == "lmstudio"
    assert {p["vendor"] for p in data["profiles"]} == {"ollama", "lmstudio"}
    client.post("/api/ai-config", json={"provider": "ollama", "endpoint": "http://localhost:11434",
                                        "model": "llama3.1", "vendor": "ollama"})
    assert client.get("/api/agents/config").get_json()["agents"]["B"]["model"] == "gemma"


def test_agent_needs_a_configured_service(client, agents):
    resp = client.post("/api/agents/config", json={"A": {"vendor": "groq", "model": "x"},
                                                   "B": {"vendor": "ollama", "model": "qwen"}})
    assert resp.status_code == 400


def test_calibration_is_blind_and_measures_lost_papers(client, agents):
    rsp_app, calls = agents
    run_id = _make_run(rsp_app)
    view = client.post(_base(run_id) + "/agents/calibration", json={"action": "sample", "size": 10, "seed": 7}).get_json()
    sample = view["calibration"]["sample"]
    assert len(sample) == 10 and view["calibration"]["metrics"] is None
    # The agents cannot screen the sample before the human has.
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "calibration"}).status_code == 409
    human = {"REL": "include", "IRR": "exclude", "CON": "include", "UNS": "unsure", "LOST": "include"}
    for row in sample:
        decision = human[row["paper"]["title"].split("-")[0]]
        resp = client.post(_base(run_id) + "/agents/calibration",
                           json={"action": "label", "paperId": row["paperId"], "decision": decision})
        assert resp.status_code == 200
    assert not calls  # no model call happened while the human was screening
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "calibration"}).status_code == 200
    view = client.get(_base(run_id) + "/agents").get_json()
    m = view["calibration"]["metrics"]
    # Relevant to the human: REL, CON, UNS, LOST (2 each) = 8; both agents exclude LOST = 2 missed.
    assert m["n"] == 10 and m["relevant"] == 8 and m["missed"] == 2
    assert m["recall"] == 0.75 and m["meetsTarget"] is False
    # An agent's "unsure" counts as include: UNS is a joint inclusion, so only CON goes to the human.
    assert m["autoExcluded"] == 4 and m["autoIncluded"] == 4 and m["toHuman"] == 2
    assert {row["title"].split("-")[0] for row in m["misses"]} == {"LOST"}
    assert m["perAgent"]["B"]["recall"] == 0.75 and m["perAgent"]["A"]["recall"] == 0.5
    # Labels are locked once the agents have screened the sample.
    resp = client.post(_base(run_id) + "/agents/calibration",
                       json={"action": "label", "paperId": sample[0]["paperId"], "decision": "exclude"})
    assert resp.status_code == 409
    # Calibration answers never become screening decisions.
    assert not _run(rsp_app, run_id).get("screeningDecisions")


def test_full_run_decides_agreements_and_leaves_conflicts_to_the_human(client, agents):
    rsp_app, _ = agents
    run_id = _make_run(rsp_app)
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "full"}).status_code == 200
    view = client.get(_base(run_id) + "/agents").get_json()
    assert view["job"]["state"] == "done" and view["job"]["done"] == 10
    st = view["stage"]
    assert st["reviewers"] == ["Agent A (qwen)", "Agent B (gemma)"]
    assert (st["agreedInclude"], st["agreedExclude"], st["conflicts"], st["pending"]) == (4, 4, 2, 0)
    decisions = _run(rsp_app, run_id)["screeningDecisions"]
    assert decisions["doi:10.1/irr0"]["decision"] == "exclude"
    assert decisions["doi:10.1/irr0"]["decidedBy"] == "agents"
    assert decisions["doi:10.1/rel0"]["aiModels"] == ["qwen", "gemma"]
    assert "doi:10.1/con0" not in decisions
    assert decisions["doi:10.1/uns0"]["decision"] == "include"  # both unsure: an uncertain record goes on
    dual = _base(run_id) + "/dual-screening/title-abstract"
    version = client.get(dual).get_json()["stage"]["version"]
    # Humans cannot overwrite an agent's review...
    resp = client.put(dual, json={"version": version, "paperId": "doi:10.1/con0", "action": "review",
                                  "reviewer": 0, "decision": "include", "reason": ""})
    assert resp.status_code == 409
    # ...but they adjudicate the conflicts.
    resp = client.put(dual, json={"version": version, "paperId": "doi:10.1/con0", "action": "adjudicate",
                                  "decision": "include", "reason": "Meets IC1", "adjudicator": "Eduardo"})
    assert resp.status_code == 200
    final = _run(rsp_app, run_id)["screeningDecisions"]["doi:10.1/con0"]
    assert final["decision"] == "include" and final["decidedBy"] == "adjudicator"
    report = rsp_app._agent_report(_run(rsp_app, run_id))
    assert report["summary"]["adjudicated"] == 1 and report["agents"]["A"]["model"] == "qwen"


def test_full_run_resumes_only_missing_reviews(client, agents, monkeypatch):
    rsp_app, calls = agents
    run_id = _make_run(rsp_app, per_prefix=1)
    real = rsp_app._ai_chat

    def flaky(cfg, system_prompt, user_prompt, timeout=60, schema=None, think=False, options=None):
        if "Researcher B" in system_prompt and "REL-0" in user_prompt:
            raise ValueError("server busy")
        return real(cfg, system_prompt, user_prompt, timeout, schema, think, options)

    monkeypatch.setattr(rsp_app, "_ai_chat", flaky)
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    view = client.get(_base(run_id) + "/agents").get_json()
    assert view["job"]["errorCount"] == 1 and view["stage"]["pending"] == 1
    monkeypatch.setattr(rsp_app, "_ai_chat", real)
    calls.clear()
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    assert calls == [("B", "REL-0 paper")]
    assert client.get(_base(run_id) + "/agents").get_json()["stage"]["pending"] == 0


def test_full_run_needs_a_run_without_decisions(client, agents):
    rsp_app, _ = agents
    run_id = _make_run(rsp_app, decisions={"doi:10.1/rel0": {"decision": "include", "reason": "", "timestamp": "t"}})
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "full"}).status_code == 409


def test_changed_criteria_cannot_mix_into_a_started_screening(client, agents):
    rsp_app, _ = agents
    run_id = _make_run(rsp_app, per_prefix=1)
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    client.post("/api/protocol", json={"inclusionCriteria": "Only industrial case studies " + run_id})
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "full"}).status_code == 409


def test_job_stops_when_every_paper_fails(client, agents, monkeypatch):
    rsp_app, _ = agents
    run_id = _make_run(rsp_app, per_prefix=4)  # 20 papers

    def broken(*args, **kwargs):
        raise ValueError("model not found")

    monkeypatch.setattr(rsp_app, "_ai_chat", broken)
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    job = client.get(_base(run_id) + "/agents").get_json()["job"]
    assert job["state"] == "error" and "Stopped" in job["message"]
    assert job["done"] < 20


def test_wilson_interval():
    import app as rsp_app
    assert rsp_app._wilson_interval(0, 0) is None
    low, high = rsp_app._wilson_interval(10, 10)
    assert 0.70 < low < 0.73 and high == 1.0


def test_agent_prompts_carry_role_criteria_and_run_filters(client):
    import app as rsp_app
    prompts, digest = rsp_app._agent_prompts(
        {"query": "agile", "filters": {"includeTerms": ["scrum"], "excludeTerms": "hardware"}},
        protocol={"inclusionCriteria": "Primary studies"})
    assert prompts["A"].startswith("You are Researcher A")
    assert "do not see the other screener's decision" in prompts["B"]
    for agent in ("A", "B"):
        assert "Inclusion criteria: Primary studies" in prompts[agent]
        assert "papers should relate to: scrum" in prompts[agent]
        assert "papers about the following are excluded: hardware" in prompts[agent]
        assert '"exclusions"' in prompts[agent] and prompts[agent].rstrip().endswith('the status is "unclear".')
    assert "advocate for inclusion" in prompts["B"]
    assert prompts["checkCriteria"] == "" and prompts["method"] == "criteria-v4"
    assert len(digest) == 12


CERTUM_LIKE = (
    "Exclude when any of these applies:\n"
    "EC1: AI is the object being assured. Exception: do not exclude a continuous assurance process.\n"
    "EC2: the primary contribution is LLM-based hazard analysis. If such analysis is only input to an "
    "assurance case, judge IC3 on the assurance case.\n"
    "EC7: generic software engineering task; keep it when the output is checked against a standard.\n"
    "EC10: outside the time window.\n"
    "EC13: non-technical item: editorial, keynote.")


def test_criteria_with_exceptions_are_found_by_code():
    import app as rsp_app
    assert rsp_app._criteria_with_exceptions(CERTUM_LIKE) == {"EC1", "EC2", "EC7"}
    assert rsp_app._criteria_with_exceptions("Studies in English only") == set()
    assert rsp_app._criterion_code("EC 1: AI is the object") == "EC1"


def test_decision_is_derived_from_the_criteria():
    import app as rsp_app
    text = "Title: Safety cases for neural networks\nAbstract: We argue a CNN is safe using GSN."
    derive = rsp_app._agent_structured_decision

    def exc(status="met", evidence="neural networks", exception="none", criterion="EC1"):
        return {"criterion": criterion, "status": status, "evidence": evidence, "exception": exception}

    met = {"status": "met", "evidence": "GSN"}
    not_met = {"status": "not_met", "evidence": "a CNN is safe"}
    unclear = {"status": "unclear", "evidence": ""}
    # A met criterion with quoted evidence and no exception excludes, citing it.
    out = derive({"inclusion": unclear, "exclusions": [exc()], "reason": "AI is the object", "confidence": 95}, text)
    assert out["decision"] == "exclude" and out["reason"].startswith('EC1: "neural networks"')
    # Evidence that is not in the paper does not count: the model is in doubt.
    assert derive({"inclusion": unclear, "exclusions": [exc(evidence="runtime monitor for drones")]}, text)[
        "decision"] == "unsure"
    # An exception that applies saves the paper; one in doubt sends it to a human.
    assert derive({"inclusion": met, "exclusions": [exc(exception="applies")]}, text)["decision"] == "include"
    assert derive({"inclusion": met, "exclusions": [exc(exception="unclear")]}, text)["decision"] == "unsure"
    # Inclusion met and an exclusion met contradict each other.
    assert derive({"inclusion": met, "exclusions": [exc()]}, text)["decision"] == "unsure"
    # Failing the inclusion criteria excludes only with evidence and nothing in doubt.
    assert derive({"inclusion": not_met, "exclusions": []}, text)["decision"] == "exclude"
    assert derive({"inclusion": not_met, "exclusions": [exc(status="unclear")]}, text)["decision"] == "unsure"
    assert derive({"inclusion": {"status": "not_met", "evidence": "railway signalling"}, "exclusions": []},
                  text)["decision"] == "unsure"
    assert derive({"inclusion": met, "exclusions": []}, text)["decision"] == "include"
    assert derive({"inclusion": unclear, "exclusions": []}, text)["decision"] == "unsure"
    # A criterion listed as not applying is ignored.
    assert derive({"inclusion": met, "exclusions": [exc(status="not_met")]}, text)["decision"] == "include"


def test_joint_exclusions_under_criteria_with_exceptions_are_rechecked(client, agents, monkeypatch):
    rsp_app, calls = agents
    monkeypatch.setattr(rsp_app, "_load_protocol", lambda: {"exclusionCriteria": CERTUM_LIKE})
    run_id = _make_run(rsp_app, per_prefix=1)
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "full"}).status_code == 200
    checks = [c for c in calls if c[0].startswith("check:")]
    # Only the papers both agents excluded (IRR, LOST) are re-checked, by each agent's own model, reasoning on.
    assert sorted((c[0], c[1]) for c in checks) == [("check:gemma", "IRR-0 paper"), ("check:gemma", "LOST-0 paper"),
                                                    ("check:qwen", "IRR-0 paper"), ("check:qwen", "LOST-0 paper")]
    assert all(c[2] is True for c in checks)
    run = _run(rsp_app, run_id)
    decisions = run["screeningDecisions"]
    assert decisions["doi:10.1/irr0"]["decision"] == "exclude"  # upheld
    assert "doi:10.1/lost0" not in decisions                     # not upheld: a human decides
    review = run["dualScreening"]["title-abstract"]["records"]["doi:10.1/lost0"]["reviews"]["0"]
    assert review["decision"] == "unsure" and review["initialDecision"] == "exclude"
    assert review["check"]["verdict"] == "exception_applies"
    assert review["criteria"]["exclusions"][0]["criterion"] == "EC1"
    stage = run["dualScreening"]["title-abstract"]
    assert stage["prompts"]["checkCriteria"] == "EC1, EC2, EC7"
    view = client.get(_base(run_id) + "/agents").get_json()
    assert view["stage"]["agreedExclude"] == 1 and view["stage"]["conflicts"] == 2  # CON and LOST


def test_failed_recheck_sends_the_paper_to_a_human(client, agents, monkeypatch):
    rsp_app, _ = agents
    monkeypatch.setattr(rsp_app, "_load_protocol", lambda: {"exclusionCriteria": CERTUM_LIKE})
    run_id = _make_run(rsp_app, per_prefix=1, prefixes=["IRR"])
    real = rsp_app._ai_chat

    def no_reasoning(cfg, system_prompt, user_prompt, timeout=60, schema=None, think=False, options=None):
        if think:
            raise ValueError("timed out")
        return real(cfg, system_prompt, user_prompt, timeout, schema, think, options)

    monkeypatch.setattr(rsp_app, "_ai_chat", no_reasoning)
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    run = _run(rsp_app, run_id)
    assert "doi:10.1/irr0" not in run["screeningDecisions"]
    review = run["dualScreening"]["title-abstract"]["records"]["doi:10.1/irr0"]["reviews"]["1"]
    assert review["decision"] == "unsure" and review["check"]["verdict"] == "unclear"


# --- Audit of the papers both agents excluded ---

def _finished_run(client, rsp_app, per_prefix=2):
    run_id = _make_run(rsp_app, per_prefix=per_prefix)
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "full"}).status_code == 200
    return run_id


def test_audit_needs_a_finished_agent_run(client, agents, monkeypatch):
    rsp_app, _ = agents
    run_id = _make_run(rsp_app)
    # No agent screening yet.
    assert client.post(_base(run_id) + "/agents/audit", json={"action": "sample"}).status_code == 409
    real = rsp_app._ai_chat

    def flaky(cfg, system_prompt, user_prompt, timeout=60, schema=None, think=False, options=None):
        if "REL-0" in user_prompt:
            raise ValueError("server busy")
        return real(cfg, system_prompt, user_prompt, timeout, schema, think, options)

    monkeypatch.setattr(rsp_app, "_ai_chat", flaky)
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    # One paper still lacks the agents' reviews, so the population is not final.
    assert client.post(_base(run_id) + "/agents/audit", json={"action": "sample"}).status_code == 409


def test_audit_samples_only_joint_exclusions_and_reverses_relevant_papers(client, agents):
    rsp_app, _ = agents
    run_id = _finished_run(client, rsp_app)
    view = client.get(_base(run_id) + "/agents").get_json()
    assert view["audit"] == {"exists": False, "population": 4, "defaultSize": 300}  # IRR and LOST, 2 each
    view = client.post(_base(run_id) + "/agents/audit", json={"action": "sample", "size": 300, "seed": 3}).get_json()
    audit = view["audit"]
    assert audit["size"] == 4 and audit["population"] == 4 and audit["metrics"] is None
    assert {row["paper"]["title"].split("-")[0] for row in audit["sample"]} == {"IRR", "LOST"}
    assert "reason" not in str(audit["sample"])  # blind: no agent reasons while screening
    for row in audit["sample"]:
        decision = "include" if row["paper"]["title"].startswith("LOST") else "exclude"
        client.post(_base(run_id) + "/agents/audit",
                    json={"action": "label", "paperId": row["paperId"], "decision": decision})
    decisions = _run(rsp_app, run_id)["screeningDecisions"]
    assert decisions["doi:10.1/lost0"]["decision"] == "include"
    assert decisions["doi:10.1/lost0"]["decidedBy"] == "audit"
    assert decisions["doi:10.1/irr0"]["decision"] == "exclude"
    assert decisions["doi:10.1/irr0"]["decidedBy"] == "agents"
    view = client.get(_base(run_id) + "/agents").get_json()
    m = view["audit"]["metrics"]
    assert (m["n"], m["found"], m["population"], m["unaudited"], m["maxRemaining"]) == (4, 2, 4, 0, 0)
    assert {p["title"].split("-")[0] for p in m["foundPapers"]} == {"LOST"}
    assert m["foundPapers"][0]["reasons"]["A"] == 'EC1: "LOST-0 paper". A says exclude'
    assert view["stage"]["auditReversed"] == 2 and view["stage"]["agreedExclude"] == 2
    # Changing your mind restores the agents' exclusion.
    client.post(_base(run_id) + "/agents/audit", json={"action": "label", "paperId": "doi:10.1/lost0", "decision": "exclude"})
    assert _run(rsp_app, run_id)["screeningDecisions"]["doi:10.1/lost0"]["decidedBy"] == "agents"
    report = rsp_app._agent_report(_run(rsp_app, run_id))
    assert report["audit"]["found"] == 1 and "foundPapers" not in report["audit"]


def test_audit_with_nothing_found_bounds_the_exclusions(client, agents):
    rsp_app, _ = agents
    run_id = _finished_run(client, rsp_app, per_prefix=5)  # 10 joint exclusions
    view = client.post(_base(run_id) + "/agents/audit", json={"action": "sample", "size": 5, "seed": 1}).get_json()
    for row in view["audit"]["sample"]:
        client.post(_base(run_id) + "/agents/audit", json={"action": "label", "paperId": row["paperId"], "decision": "exclude"})
    m = client.get(_base(run_id) + "/agents").get_json()["audit"]["metrics"]
    # 0 of 5 from 10: with 4 relevant, P(none sampled) = C(6,5)/C(10,5) = 2.4% < 5%; with 3 it is 8.3%.
    assert m["found"] == 0 and m["upper"] == 0.3
    assert (m["unaudited"], m["estimatedRemaining"], m["maxRemaining"]) == (5, 0, 3)


def test_audit_reset_undoes_its_reversals(client, agents):
    rsp_app, _ = agents
    run_id = _finished_run(client, rsp_app)
    view = client.post(_base(run_id) + "/agents/audit", json={"action": "sample", "size": 4, "seed": 3}).get_json()
    for row in view["audit"]["sample"]:
        client.post(_base(run_id) + "/agents/audit", json={"action": "label", "paperId": row["paperId"], "decision": "include"})
    assert all(d["decision"] == "include" for pid, d in _run(rsp_app, run_id)["screeningDecisions"].items()
               if pid.startswith(("doi:10.1/irr", "doi:10.1/lost")))
    client.post(_base(run_id) + "/agents/audit", json={"action": "reset"})
    run = _run(rsp_app, run_id)
    assert "audit" not in run["agentScreening"]
    assert all(d["decision"] == "exclude" and d["decidedBy"] == "agents" for pid, d in run["screeningDecisions"].items()
               if pid.startswith(("doi:10.1/irr", "doi:10.1/lost")))


def test_hypergeometric_upper_bound():
    import app as rsp_app
    bound = rsp_app._hypergeom_upper_count
    assert bound(0, 0, 10) is None
    assert bound(0, 5, 10) == 3
    assert bound(2, 4, 4) == 2            # whole population audited: nothing uncertain remains
    assert bound(3, 10, 16) == 8          # 9 relevant would make finding only 3 a 1% event
    big = bound(0, 300, 2400)             # rule of three: about 3/300 of 2400 = 24
    assert 15 <= big <= 24


# --- Growing samples and the replication record ---

def _label_all(client, run_id, kind, view, rule):
    for row in view[kind]["sample"]:
        if not row["human"]:
            client.post(_base(run_id) + f"/agents/{kind}",
                        json={"action": "label", "paperId": row["paperId"], "decision": rule(row["paper"]["title"])})


def _human(title):
    return {"REL": "include", "IRR": "exclude", "CON": "include", "UNS": "unsure", "LOST": "include"}[title.split("-")[0]]


def test_calibration_grows_without_losing_labels_or_answers(client, agents):
    rsp_app, calls = agents
    run_id = _make_run(rsp_app, per_prefix=4)  # 20 papers
    view = client.post(_base(run_id) + "/agents/calibration", json={"action": "sample", "size": 10, "seed": 5}).get_json()
    _label_all(client, run_id, "calibration", view, _human)
    client.post(_base(run_id) + "/agents/run", json={"scope": "calibration"})
    first = client.get(_base(run_id) + "/agents").get_json()["calibration"]
    old_pid = first["sample"][0]["paperId"]
    view = client.post(_base(run_id) + "/agents/calibration", json={"action": "extend", "size": 4}).get_json()
    cal = view["calibration"]
    assert cal["size"] == 14 and cal["labelled"] == 10 and cal["metrics"] is None
    assert [r["paperId"] for r in cal["sample"][:10]] == [r["paperId"] for r in first["sample"]]
    # Papers the agents already screened keep their label; new ones still need yours.
    resp = client.post(_base(run_id) + "/agents/calibration", json={"action": "label", "paperId": old_pid, "decision": "exclude"})
    assert resp.status_code == 409
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "calibration"}).status_code == 409
    _label_all(client, run_id, "calibration", view, _human)
    calls.clear()
    client.post(_base(run_id) + "/agents/run", json={"scope": "calibration"})
    assert len(calls) == 8  # only the 4 new papers, once per agent
    cal = client.get(_base(run_id) + "/agents").get_json()["calibration"]
    assert cal["metrics"]["n"] == 14
    assert _run(rsp_app, run_id)["agentScreening"]["calibration"]["extensions"][0]["added"] == 4


def test_audit_grows_until_every_exclusion_is_audited(client, agents):
    rsp_app, _ = agents
    run_id = _finished_run(client, rsp_app, per_prefix=3)  # 6 joint exclusions
    view = client.post(_base(run_id) + "/agents/audit", json={"action": "sample", "size": 2, "seed": 2}).get_json()
    _label_all(client, run_id, "audit", view, lambda t: "exclude")
    view = client.post(_base(run_id) + "/agents/audit", json={"action": "extend", "size": 2}).get_json()
    assert (view["audit"]["size"], view["audit"]["labelled"], view["audit"]["metrics"]) == (4, 2, None)
    _label_all(client, run_id, "audit", view, lambda t: "exclude")
    view = client.post(_base(run_id) + "/agents/audit", json={"action": "extend", "size": 100}).get_json()
    assert view["audit"]["size"] == 6 and view["audit"]["population"] == 6
    _label_all(client, run_id, "audit", view, lambda t: "exclude")
    m = client.get(_base(run_id) + "/agents").get_json()["audit"]["metrics"]
    assert (m["n"], m["unaudited"], m["maxRemaining"]) == (6, 0, 0)
    assert client.post(_base(run_id) + "/agents/audit", json={"action": "extend", "size": 1}).status_code == 409


def _package(client, run_id):
    import io
    import zipfile
    resp = client.post("/api/export-replication-package",
                       json={"keywords": "agile", "databases": ["hal"], "filters": {}, "runId": run_id})
    assert resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(resp.data))
    return {name.split("/", 1)[1] if "/" in name else name: name for name in zf.namelist()}, zf


def test_replication_package_records_prompts_calibration_and_audit(client, agents):
    import csv
    import io
    rsp_app, _ = agents
    run_id = _make_run(rsp_app)
    view = client.post(_base(run_id) + "/agents/calibration", json={"action": "sample", "size": 10, "seed": 7}).get_json()
    _label_all(client, run_id, "calibration", view, _human)
    client.post(_base(run_id) + "/agents/run", json={"scope": "calibration"})
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    view = client.post(_base(run_id) + "/agents/audit", json={"action": "sample", "size": 4, "seed": 3}).get_json()
    _label_all(client, run_id, "audit", view, _human)
    stage = _run(rsp_app, run_id)["dualScreening"]["title-abstract"]
    assert stage["prompts"]["A"].startswith("You are Researcher A")
    names, zf = _package(client, run_id)
    prompts = zf.read(names["03_protocol/agent_prompts.md"]).decode("utf-8")
    assert stage["prompts"]["A"] in prompts and stage["prompts"]["B"] in prompts
    assert "same prompts as the full screening" in prompts
    record = json.loads(zf.read(names["02_data/agent_screening.json"]))
    assert record["agents"]["A"]["model"] == "qwen" and record["calibration"]["seed"] == 7
    assert len(record["calibration"]["human"]) == 10 and record["audit"]["metrics"]["n"] == 4
    cal_rows = list(csv.DictReader(io.StringIO(zf.read(names["02_data/agent_calibration.csv"]).decode("utf-8"))))
    assert len(cal_rows) == 10 and {"your_decision", "agent_a_reason", "pair_outcome"} <= set(cal_rows[0])
    audit_rows = list(csv.DictReader(io.StringIO(zf.read(names["02_data/agent_audit.csv"]).decode("utf-8"))))
    reversed_rows = [r for r in audit_rows if r["title"].startswith("LOST")]
    assert reversed_rows and all(r["reversed_to_full_text"] == "yes" for r in reversed_rows)
    checklist = zf.read(next(n for n in zf.namelist() if n.endswith("PRISMA_evidence_checklist.txt"))).decode("utf-8")
    assert "[OK] 8: AI agent screening" in checklist and "[OK] 8: AI agent prompts" in checklist


def test_replication_package_without_agents_has_no_agent_files(client, agents):
    rsp_app, _ = agents
    run_id = _make_run(rsp_app)
    names, zf = _package(client, run_id)
    assert not any("agent_" in name for name in names)
    checklist = zf.read(next(n for n in zf.namelist() if n.endswith("PRISMA_evidence_checklist.txt"))).decode("utf-8")
    assert "AI agent" not in checklist


# --- Agent C (verifier) and fixed rules ---

def test_agent_c_verifies_joint_decisions_blind_and_with_reasoning(client, agents, monkeypatch):
    rsp_app, calls = agents
    monkeypatch.setattr(rsp_app, "_load_protocol", lambda: {"exclusionCriteria": CERTUM_LIKE})
    resp = client.post("/api/agents/config", json={"A": {"vendor": "ollama", "model": "qwen"},
                                                   "B": {"vendor": "lmstudio", "model": "gemma"},
                                                   "C": {"vendor": "ollama", "model": "gpt-oss"}})
    assert resp.status_code == 200 and resp.get_json()["agents"]["C"]["model"] == "gpt-oss"
    run_id = _make_run(rsp_app, per_prefix=2)
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "full"}).status_code == 200
    verifier = [c for c in calls if c[0].startswith("C:")]
    # Agent C checks the papers A and B agreed on (IRR, LOST: excluded; REL and UNS, whose "unsure"
    # counts as include: included) and votes on the conflicts (CON), always with reasoning on; no self
    # re-check runs.
    assert sorted(c[1] for c in verifier) == sorted(f"{p}-{i} paper" for p in PREFIXES for i in range(2))
    assert all(c[2] for c in verifier)
    assert not [c for c in calls if c[0].startswith("check:")]
    run = _run(rsp_app, run_id)
    stage = run["dualScreening"]["title-abstract"]
    assert stage["agents"]["C"]["model"] == "gpt-oss" and "Researcher C" in stage["prompts"]["C"]
    assert "check" not in stage["prompts"]
    final = run["screeningDecisions"]["doi:10.1/irr0"]
    assert final["decision"] == "exclude" and final["aiModels"] == ["qwen", "gemma", "gpt-oss"]
    assert "doi:10.1/lost0" not in run["screeningDecisions"]  # C did not exclude it: a human decides
    review = stage["records"]["doi:10.1/lost0"]["reviews"]["1"]
    assert review["decision"] == "unsure" and review["initialDecision"] == "exclude"
    assert review["check"]["by"] == "C" and "Agent C (gpt-oss)" in review["reason"]
    # A joint inclusion Agent C excludes comes to the human instead of going to full text.
    assert run["screeningDecisions"]["doi:10.1/rel0"]["aiModels"] == ["qwen", "gemma", "gpt-oss"]
    assert "doi:10.1/rel1" not in run["screeningDecisions"]
    rel1 = stage["records"]["doi:10.1/rel1"]["reviews"]["0"]
    assert rel1["decision"] == "unsure" and rel1["reason"].startswith("Inclusion not upheld by Agent C")
    summary = client.get(_base(run_id) + "/agents").get_json()["stage"]
    assert (summary["verifiedExclusions"], summary["exclusionsNotUpheld"]) == (2, 2)
    assert (summary["verifiedInclusions"], summary["inclusionsNotUpheld"]) == (3, 1)
    # Still counted once the human has decided the paper (PRISMA item 8 reports it).
    dual = _base(run_id) + "/dual-screening/title-abstract"
    version = client.get(dual).get_json()["stage"]["version"]
    assert client.put(dual, json={"version": version, "paperId": "doi:10.1/rel1", "action": "adjudicate",
                                  "decision": "exclude", "reason": "EC1", "adjudicator": "Eduardo"}).status_code == 200
    summary = client.get(_base(run_id) + "/agents").get_json()["stage"]
    assert summary["inclusionsNotUpheld"] == 1 and summary["adjudicated"] == 1
    # Agent C stays optional.
    client.post("/api/agents/config", json={"A": {"vendor": "ollama", "model": "qwen"},
                                            "B": {"vendor": "lmstudio", "model": "gemma"}})
    assert "C" not in client.get("/api/agents/config").get_json()["agents"]


def test_fixed_rules_exclude_earlier_versions_without_the_agents(client, agents, monkeypatch):
    rsp_app, calls = agents
    monkeypatch.setattr(rsp_app, "_load_protocol", lambda: {"exclusionCriteria": (
        "EC11: not in English.\nEC12: duplicate or earlier version.\nEC13: non-technical item: editorial, keynote.")})
    run_id = str(uuid.uuid4())
    title = "REL-9 Trusta: reasoning about assurance cases with formal methods"
    docs = [{"title": title, "doi": "10.1016/j.scico.2025.103288", "abstract": "Published.", "docType": "article"},
            {"title": title + ".", "doi": "10.48550/arxiv.2309.12941", "abstract": "Preprint.", "docType": "preprint"},
            {"title": "REL-0 paper", "doi": "10.1/rel0", "abstract": "x", "docType": "editorial"},
            {"title": "REL-1 paper", "doi": "10.1/rel1", "abstract": "x", "language": "de", "languageSource": "api"},
            {"title": "REL-2 paper", "doi": "10.1/rel2", "abstract": "x", "language": "de",
             "languageSource": "detected", "languageConfidence": 0.6}]
    with open(os.path.join(rsp_app.ADHOC_RESULTS_DIR, f"{run_id}.json"), "w", encoding="utf-8") as fh:
        json.dump({"runId": run_id, "query": "q", "docs": docs, "filters": {}, "screeningDecisions": {}}, fh)
    calls.clear()
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "full"}).status_code == 200
    screened = {c[1] for c in calls}
    assert title in screened  # the published version is screened by the agents
    assert title + "." not in screened and "REL-0 paper" not in screened and "REL-1 paper" not in screened
    assert "REL-2 paper" in screened  # an uncertain language guess is left to the agents
    run = _run(rsp_app, run_id)
    decisions = run["screeningDecisions"]
    preprint = decisions["doi:10.48550/arxiv.2309.12941"]
    assert preprint["decision"] == "exclude" and preprint["decidedBy"] == "rule" and "EC12" in preprint["reason"]
    assert decisions["doi:10.1/rel0"]["decidedBy"] == "rule" and "EC13" in decisions["doi:10.1/rel0"]["reason"]
    assert decisions["doi:10.1/rel1"]["decidedBy"] == "rule" and "EC11" in decisions["doi:10.1/rel1"]["reason"]
    assert decisions["doi:10.1016/j.scico.2025.103288"]["decidedBy"] == "agents"
    summary = client.get(_base(run_id) + "/agents").get_json()
    assert summary["stage"]["ruleExcluded"] == 3
    assert summary["audit"]["population"] == 0  # rule exclusions are not the agents' judgement
    assert "EC12" in run["dualScreening"]["title-abstract"]["prompts"]["rules"]


def test_rule_codes_come_from_the_protocol():
    import app as rsp_app
    assert rsp_app._agent_rule_codes(CERTUM_LIKE) == {"nontechnical": "EC13"}
    assert rsp_app._agent_rule_codes("Studies of any language") == {}


def test_audit_reuses_calibration_labels_and_adjudicator_sees_earlier_labels(client, agents):
    rsp_app, _ = agents
    run_id = _make_run(rsp_app)
    view = client.post(_base(run_id) + "/agents/calibration", json={"action": "sample", "size": 10, "seed": 7}).get_json()
    _label_all(client, run_id, "calibration", view, _human)
    client.post(_base(run_id) + "/agents/run", json={"scope": "calibration"})
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    cal = _run(rsp_app, run_id)["agentScreening"]["calibration"]["human"]
    audit = client.post(_base(run_id) + "/agents/audit", json={"action": "sample", "size": 300, "seed": 3}).get_json()["audit"]
    in_both = [row["paperId"] for row in audit["sample"] if row["paperId"] in cal]
    assert in_both and audit["reusedFromCalibration"] == len(in_both)
    for pid in in_both:
        row = next(r for r in audit["sample"] if r["paperId"] == pid)
        assert row["human"] == cal[pid]["decision"]  # no second screening of the same paper
    lost = [pid for pid in in_both if pid.startswith("doi:10.1/lost")]
    final = _run(rsp_app, run_id)["screeningDecisions"]
    assert all(final[pid]["decidedBy"] == "audit" for pid in lost)  # included in calibration: reversed
    dual = client.get(_base(run_id) + "/dual-screening/title-abstract").get_json()
    con = next(pid for pid in cal if pid.startswith("doi:10.1/con"))
    assert dual["earlierLabels"][con] == [{"source": "calibration", "decision": cal[con]["decision"]}]


def test_agent_c_votes_on_conflicts_without_deciding_them(client, agents, monkeypatch):
    rsp_app, calls = agents
    client.post("/api/agents/config", json={"A": {"vendor": "ollama", "model": "qwen"},
                                            "B": {"vendor": "lmstudio", "model": "gemma"},
                                            "C": {"vendor": "ollama", "model": "gpt-oss"}})
    run_id = _make_run(rsp_app, per_prefix=1)
    view = client.post(_base(run_id) + "/agents/calibration", json={"action": "sample", "size": 5, "seed": 1}).get_json()
    human = {"REL": "include", "IRR": "exclude", "CON": "exclude", "UNS": "include", "LOST": "include"}
    for row in view["calibration"]["sample"]:
        client.post(_base(run_id) + "/agents/calibration", json={"action": "label", "paperId": row["paperId"],
                                                                 "decision": human[row["paper"]["title"].split("-")[0]]})
    client.post(_base(run_id) + "/agents/run", json={"scope": "calibration"})
    m = client.get(_base(run_id) + "/agents").get_json()["calibration"]["metrics"]
    # The only conflict is CON (UNS is a joint inclusion): C voted include, you exclude: one extra full text.
    assert m["conflictVotes"] == {"n": 1, "agree": 0, "wrongExclusions": 0, "wrongInclusions": 1, "unsure": 0}
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    run = _run(rsp_app, run_id)
    stage = run["dualScreening"]["title-abstract"]
    vote = stage["records"]["doi:10.1/con0"]["reviews"]["0"]["shadowVote"]
    assert vote["by"] == "C" and vote["decision"] == "include" and vote["model"] == "gpt-oss"
    assert "doi:10.1/con0" not in run["screeningDecisions"]  # the vote decides nothing
    assert stage["records"]["doi:10.1/con0"]["reviews"]["0"]["decision"] == "exclude"
    summary = client.get(_base(run_id) + "/agents").get_json()["stage"]
    assert summary["conflictVotes"] == 1 and summary["conflictVotesVsYou"] is None  # nothing adjudicated yet
    dual = _base(run_id) + "/dual-screening/title-abstract"
    version = client.get(dual).get_json()["stage"]["version"]
    client.put(dual, json={"version": version, "paperId": "doi:10.1/con0", "action": "adjudicate",
                           "decision": "exclude", "reason": "EC1", "adjudicator": "Eduardo"})
    summary = client.get(_base(run_id) + "/agents").get_json()["stage"]
    assert summary["conflictVotesVsYou"] == {"n": 1, "agree": 0, "wrongExclusions": 0, "wrongInclusions": 1,
                                             "unsure": 0}


def test_unsure_counts_as_include_but_unsure_next_to_an_exclusion_is_a_conflict(client, agents):
    rsp_app, _ = agents
    client.post("/api/agents/config", json={"A": {"vendor": "ollama", "model": "qwen"},
                                            "B": {"vendor": "lmstudio", "model": "gemma"},
                                            "C": {"vendor": "ollama", "model": "gpt-oss"}})
    run_id = _make_run(rsp_app, per_prefix=1, prefixes=["UNS", "MIX"])
    assert client.post(_base(run_id) + "/agents/run", json={"scope": "full"}).status_code == 200
    run = _run(rsp_app, run_id)
    stage = run["dualScreening"]["title-abstract"]
    decisions = run["screeningDecisions"]
    # Both unsure: a joint inclusion, checked by C, on its way to full text.
    assert decisions["doi:10.1/uns0"]["decision"] == "include" and decisions["doi:10.1/uns0"]["decidedBy"] == "agents"
    uns = stage["records"]["doi:10.1/uns0"]["reviews"]["0"]
    assert uns["decision"] == "include" and uns["initialDecision"] == "unsure"  # the agent's own answer is kept
    assert uns["check"]["kind"] == "inclusion" and uns["check"]["upheld"] is True
    # Unsure next to an exclusion: a conflict for the human, with C's vote recorded.
    assert "doi:10.1/mix0" not in decisions
    mix = stage["records"]["doi:10.1/mix0"]["reviews"]
    assert mix["0"]["decision"] == "exclude" and "shadowVote" in mix["0"]
    assert mix["1"]["decision"] == "include" and mix["1"]["initialDecision"] == "unsure"
    assert stage["prompts"]["method"] == "criteria-v4"
    summary = client.get(_base(run_id) + "/agents").get_json()["stage"]
    assert (summary["agreedInclude"], summary["conflicts"], summary["verifiedInclusions"]) == (1, 1, 1)


def test_screening_rules_are_numbered_kept_and_sent_to_the_agents(client, agents):
    rsp_app, _ = agents
    run_id = _make_run(rsp_app, per_prefix=1)
    client.post("/api/protocol", json={"inclusionCriteria": "IC3: LLM handles certification artefacts",
                                       "screeningRulings": ""})
    assert client.post("/api/protocol/rulings", json={"text": "  "}).status_code == 400
    r1 = client.post("/api/protocol/rulings", json={"text": "An LLM that builds or checks an assurance case meets IC3.",
                                                    "paperId": "doi:10.1/con0", "runId": run_id}).get_json()
    assert r1["rule"] == ("R1: An LLM that builds or checks an assurance case meets IC3. "
                          f"(source: doi:10.1/con0; run {run_id[:8]})")
    r2 = client.post("/api/protocol/rulings", json={"text": "Keynotes are EC13."}).get_json()
    assert r2["rule"] == "R2: Keynotes are EC13."
    protocol = client.get("/api/protocol").get_json()
    assert protocol["screeningRulings"].splitlines() == [r1["rule"], r2["rule"]]
    assert protocol["inclusionCriteria"].startswith("IC3")  # the rest of the protocol is kept
    prompts, _ = rsp_app._agent_prompts({"query": "q"}, protocol=protocol)
    assert "Screening rules agreed by the review team" in prompts["A"] and "R2: Keynotes are EC13." in prompts["B"]
    view = client.get(_base(run_id) + "/agents").get_json()
    assert view["rulings"] == 2 and view["rulingsFromThisRun"] == 1
    # Saving the protocol form keeps the rules it was given.
    client.post("/api/protocol", json=dict(protocol))
    assert client.get("/api/protocol").get_json()["screeningRulings"] == protocol["screeningRulings"]
    client.post("/api/protocol", json={"screeningRulings": ""})


def test_decided_conflicts_become_worked_examples_for_the_agents(client, agents):
    rsp_app, _ = agents
    client.post("/api/protocol", json={"exclusionCriteria": "EC1: AI is the object being assured.",
                                       "screeningExamples": ""})
    run_id = _make_run(rsp_app, per_prefix=1)
    assert client.post("/api/protocol/examples", json={"runId": run_id}).status_code == 409  # nothing decided yet
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    dual = _base(run_id) + "/dual-screening/title-abstract"
    version = client.get(dual).get_json()["stage"]["version"]
    assert client.put(dual, json={"version": version, "paperId": "doi:10.1/con0", "action": "adjudicate",
                                  "decision": "exclude", "criterion": "EC1", "reason": "EC1: the LLM itself is assured",
                                  "adjudicator": "ER"}).status_code == 200
    out = client.post("/api/protocol/examples", json={"runId": run_id}).get_json()
    assert out["added"] == 1 and out["examples"] == 1
    line = out["screeningExamples"]
    assert line == 'E1 [doi:10.1/con0]: "CON-0 paper" → exclude (EC1): the LLM itself is assured'
    # Asking again adds nothing: each paper is an example once.
    assert client.post("/api/protocol/examples", json={"runId": run_id}).get_json()["added"] == 0
    protocol = client.get("/api/protocol").get_json()
    assert protocol["screeningExamples"] == line and protocol["exclusionCriteria"].startswith("EC1")
    prompts, _ = rsp_app._agent_prompts({"query": "q"}, protocol=protocol)
    assert "Worked examples" in prompts["A"] and line in prompts["B"]
    view = client.get(_base(run_id) + "/agents").get_json()
    assert view["examples"] == 1 and view["examplesFromThisRun"] == 1  # the example is a paper of this run
    client.post("/api/protocol", json={"screeningExamples": ""})


def test_worked_examples_show_every_code_and_the_tag():
    import app as rsp_app
    line = rsp_app._example_line(3, "doi:10.1/x", "T", {"decision": "exclude", "codes": ["EC6", "EC8", "EC13"],
                                                        "criterion": "EC6", "reason": "EC6 (also EC8, EC13): off-domain keynote"})
    assert line == 'E3 [doi:10.1/x]: "T" → exclude (EC6; also EC8, EC13): off-domain keynote'
    line = rsp_app._example_line(1, "doi:10.1/y", "U", {"decision": "include", "tag": "context",
                                                        "reason": "Include (context): evolving assurance"})
    assert line == 'E1 [doi:10.1/y]: "U" → include (context): evolving assurance'


def test_long_instructions_get_a_larger_context_window():
    import app as rsp_app
    short, long_ = "x" * 6000, "x" * 29000  # a protocol alone; a protocol with 57 worked examples
    assert rsp_app._agent_ollama_options(short)["num_ctx"] == 12288
    assert rsp_app._agent_ollama_options(long_) == {"num_ctx": 20480, "num_predict": 700}
    # Screening and re-check of one model get the same window: no model reload between them.
    assert rsp_app._agent_ollama_options(long_, True)["num_ctx"] == 20480
    assert rsp_app._agent_ollama_options("x" * 500000)["num_ctx"] == 32768  # capped


def test_agents_see_the_record_keywords():
    import app as rsp_app
    text = rsp_app._screening_user_prompt({"title": "T", "abstract": "A", "keywords": ["LLM", " safety  case ", ""]})
    assert text.splitlines() == ["Title: T", "Keywords: LLM; safety case", "Abstract: A"]
    text = rsp_app._screening_user_prompt({"title": "T", "abstract": "A", "keywords": "DO-178C; certification"})
    assert "Keywords: DO-178C; certification" in text
    assert "Keywords" not in rsp_app._screening_user_prompt({"title": "T", "abstract": "A"})


def test_decisions_record_the_criterion_code_and_tag(client, agents, monkeypatch):
    rsp_app, _ = agents
    monkeypatch.setattr(rsp_app, "_load_protocol", lambda: {"exclusionCriteria": "EC12: duplicate or earlier version."})
    run_id = _make_run(rsp_app, per_prefix=1)
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    decisions = _run(rsp_app, run_id)["screeningDecisions"]
    assert decisions["doi:10.1/irr0"]["criterion"] == "EC1"  # the criterion both agents cited
    assert "criterion" not in decisions["doi:10.1/rel0"]
    dual = _base(run_id) + "/dual-screening/title-abstract"
    version = client.get(dual).get_json()["stage"]["version"]
    resp = client.put(dual, json={"version": version, "paperId": "doi:10.1/con0", "action": "adjudicate",
                                  "decision": "include", "reason": "Include (context): EC1 exception",
                                  "adjudicator": "ER", "tag": "context", "criterion": "ec 1"})
    assert resp.status_code == 200
    final = _run(rsp_app, run_id)["screeningDecisions"]["doi:10.1/con0"]
    assert (final["tag"], final["adjudicator"]) == ("context", "ER")
    assert "criterion" not in final and "codes" not in final  # codes belong to exclusions only


def test_an_exclusion_keeps_every_code_and_derives_the_primary_one(client, agents, monkeypatch):
    rsp_app, _ = agents
    monkeypatch.setattr(rsp_app, "_load_protocol", lambda: {"exclusionCriteria": (
        "EC1: AI is the object.\nEC6: off-domain.\nEC13: non-technical item.\nEC15: not peer reviewed.")})
    run_id = _make_run(rsp_app, per_prefix=1)
    client.post(_base(run_id) + "/agents/run", json={"scope": "full"})
    dual = _base(run_id) + "/dual-screening/title-abstract"
    version = client.get(dual).get_json()["stage"]["version"]
    # Ticked in any order: stored in the protocol's order, the first one is the primary code.
    resp = client.put(dual, json={"version": version, "paperId": "doi:10.1/con0", "action": "adjudicate",
                                  "decision": "exclude", "reason": "EC6 (also EC13, EC15): a keynote off-domain",
                                  "adjudicator": "ER", "codes": ["EC15", "ec 13", "EC6", "EC6"]})
    assert resp.status_code == 200
    final = _run(rsp_app, run_id)["screeningDecisions"]["doi:10.1/con0"]
    assert final["codes"] == ["EC6", "EC13", "EC15"] and final["criterion"] == "EC6"
    # An older decision with one code reads as a one-code list.
    assert rsp_app._decision_codes({"criterion": "EC1"}) == ["EC1"] and rsp_app._decision_codes({}) == []


def test_joint_exclusions_record_the_first_shared_code_and_flag_code_conflicts():
    import app as rsp_app
    order = ["EC1", "EC2", "EC6", "EC13"]
    same = rsp_app._joint_codes(["EC1", "EC6"], ["EC1"], order)
    assert same == {"codes": ["EC1", "EC6"], "criterion": "EC1"}  # same primary: no conflict
    overlap = rsp_app._joint_codes(["EC1", "EC6"], ["EC6", "EC13"], order)
    assert overlap["criterion"] == "EC6" and overlap["codes"] == ["EC1", "EC6", "EC13"]
    assert overlap["codeConflict"] == {"codes": [["EC1", "EC6"], ["EC6", "EC13"]], "shared": ["EC6"]}
    apart = rsp_app._joint_codes(["EC13"], ["EC2"], order)
    assert apart["criterion"] == "EC2" and apart["codeConflict"]["shared"] == []  # none shared: first in order
    assert rsp_app._joint_codes([], [], order) == {}


def test_overview_lists_the_criteria_the_agents_re_check(client, agents):
    # Only a criterion whose own line carries an exception is re-checked on a joint exclusion;
    # the AI agents page lists them before the run.
    rsp_app, _ = agents
    client.post("/api/protocol", json={"exclusionCriteria": (
        "EC1: AI is the object being assured. Exception: do not exclude a continuous assurance process.\n"
        "EC2: LLM-based hazard analysis.\n"
        "EC3: generic software engineering task; keep it when the output is checked against a standard.")})
    run_id = _make_run(rsp_app, per_prefix=1)
    view = client.get(_base(run_id) + "/agents").get_json()
    assert view["exclusionCodes"] == ["EC1", "EC2", "EC3"]
    assert view["checkCriteria"] == ["EC1", "EC3"]
    client.post("/api/protocol", json={"exclusionCriteria": "EC1: AI is the object being assured.\nEC2: hazard analysis."})
    view = client.get(_base(run_id) + "/agents").get_json()
    assert view["exclusionCodes"] == ["EC1", "EC2"] and view["checkCriteria"] == []
