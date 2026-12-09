from __future__ import annotations

from omni.ampl.mcp.affordance import generate_tools
from omni.ampl.mcp.locator import LocatorQuery, locate, score_node
from omni.ampl.mcp.loop import operate
from omni.ampl.mcp.memory import AppModelMemory
from omni.ampl.mcp.policy import rank_tools
from omni.ampl.mcp.residency import AmplExecutor, AppModelResidency
from omni.ampl.mcp.risk import classify_risk
from omni.ampl.mcp.state import UINode, UIState
from omni.orchestrator.taskgraph import Task, schedule


def test_state_signature_normalizes_digits_and_timestamps():
    s1 = UIState("app", "Win 12:34", [UINode("0/0", "push button", "Save 12:34 item 99", ("click",))])
    s2 = UIState("app", "Win 15:01", [UINode("0/0", "push button", "Save 15:01 item 42", ("click",))])
    assert s1.signature() == s2.signature()

    s3 = UIState("app", "Win 15:01", [UINode("0/0", "push button", "Export", ("click",))])
    diff = s1.diff(s3)
    assert diff.changed and diff.signature_changed


def test_risk_classification():
    assert classify_risk("Delete file", "push button", "click") == "consequential"
    assert classify_risk("Enter OTP", "entry", "type") == "credential"
    assert classify_risk("Secret", "password text", "type") == "credential"
    assert classify_risk("Save draft", "push button", "click") == "reversible"
    assert classify_risk("Status", "label", "read") == "read-only"


def test_required_locator_healing_and_ambiguity():
    save_as = UINode("0/0", "menu item", "Save As...", ("click",), parent_name="File", sibling_names=("Open", "Close"))
    share = UINode("0/1", "menu item", "Share", ("click",), parent_name="File", sibling_names=("Open", "Close"))
    q = LocatorQuery("Save", role="menu item", parent_name="File", sibling_names=("Open", "Close"))

    s_save_as = score_node(q, save_as)
    s_share = score_node(q, share)
    assert round(s_save_as, 2) == 0.98 or round(s_save_as, 2) == 0.97
    assert 0.75 <= s_share <= 0.78

    healed = locate(q, [share, save_as])
    assert not healed.ambiguous and healed.node == save_as

    close_n = UINode("0/0", "push button", "Close", ("click",))
    clone_n = UINode("0/1", "push button", "Clone", ("click",))
    amb = locate(LocatorQuery("Cloze", role="push button"), [close_n, clone_n])
    assert amb.ambiguous is True
    assert amb.node is None


def test_memory_skill_promotion_and_deletion_and_standing_approval(tmp_path):
    mem = AppModelMemory(tmp_path / "appmodels.db")
    trace = [
        {"tool": "notes.type_search", "kind": "type", "label": "Search", "text": "alpha"},
        {"tool": "notes.click_open", "kind": "click", "label": "Open", "text": ""},
    ]
    sk1 = mem.induce_skill("notes", "find note", trace, verified=True)
    assert sk1 is not None and sk1.promoted is False
    assert sk1.steps[0]["text"] == "{slot}"

    sk2 = mem.induce_skill("notes", "find note", trace, verified=True)
    assert sk2 is not None and sk2.promoted is True
    assert mem.get_skill("notes", "find note", promoted_only=True) is not None

    # 2 consecutive failures delete the skill
    assert mem.record_skill_outcome("notes", "find note", False) is True
    assert mem.record_skill_outcome("notes", "find note", False) is False
    assert mem.get_skill("notes", "find note", promoted_only=False) is None

    # Standing approval: allowed for send, rejected for delete/pay
    assert mem.add_standing_approval("mail", "mail.click_send", days=30) is True
    assert mem.has_standing_approval("mail", "mail.click_send") is True
    assert mem.add_standing_approval("mail", "mail.click_delete", days=30) is False
    assert mem.add_standing_approval("shop", "shop.click_pay", days=30) is False


def test_policy_ranking_and_operate_interrupts(tmp_path):
    mem = AppModelMemory(tmp_path / "appmodels.db")
    state = UIState("app", "App", [UINode("0/0", "push button", "Delete all", ("click",))])
    tools = generate_tools(state)
    ranked = rank_tools("delete", state, tools, mem)
    assert len(ranked) == 1

    # 1. Consequential without standing approval -> interrupt
    res_cons = operate("delete", "app", memory=mem, state_observer=lambda: state)
    assert res_cons.interrupted and res_cons.interrupt_reason == "consequential_action"

    # 2. Credential focused -> interrupt
    cred_state = UIState("app", "Login", [UINode("0/0", "push button", "Next", ("click",))], focus="Password")
    res_cred = operate("login", "app", memory=mem, state_observer=lambda: cred_state)
    assert res_cred.interrupted and res_cred.interrupt_reason == "credential_focused"

    # 3. Unexpected dialog -> interrupt
    dlg_state = UIState("app", "Confirm", [UINode("0/0", "dialog", "Alert"), UINode("0/1", "push button", "OK", ("click",))])
    res_dlg = operate("ok", "app", memory=mem, state_observer=lambda: dlg_state)
    assert res_dlg.interrupted and res_dlg.interrupt_reason == "unexpected_dialog"

    # 4. Low posterior (<0.35 after >=3 tries) -> interrupt
    rev_state = UIState("app", "Main", [UINode("0/0", "push button", "Refresh", ("click",))])
    t_name = generate_tools(rev_state)[0].name
    for _ in range(4):
        mem.record_transition("app", rev_state.signature(), t_name, rev_state.signature(), False)
    res_low = operate("refresh", "app", memory=mem, state_observer=lambda: rev_state)
    assert res_low.interrupted and res_low.interrupt_reason == "low_posterior"

    # 5. Same signature 3x -> no_progress interrupt
    mem2 = AppModelMemory(tmp_path / "app2.db")
    res_np = operate("refresh", "app", memory=mem2, state_observer=lambda: rev_state, key_sender=lambda _k: True)
    assert res_np.interrupted and res_np.interrupt_reason == "no_progress"


def test_ampl_residency_eviction_and_lazy_reload(tmp_path):
    mem = AppModelMemory(tmp_path / "res.db")
    for app in ("app1", "app2", "app3"):
        mem.record_state(app, f"sig-{app}", app, 3)

    # Budget 1.2 MB fits at most 2 modules (each ~0.502 MB)
    res = AppModelResidency(mem, budget_mb=1.2)
    resident = res.sync({"app1": 1.0})
    assert len(resident) <= 2
    assert len(res.ram_cache) <= 2

    # Evicted/non-resident model reloads lazily from SQLite
    loaded = res.get_model("app3")
    assert loaded["app"] == "app3"
    assert loaded["rows"] >= 1


def test_ampl_executor_runs_non_ui_schedule(tmp_path):
    mem = AppModelMemory(tmp_path / "exec.db")
    tasks = [
        Task(id="g1", text="Generate notes", kind="gen", est_s=2.0),
        Task(id="s1", text="Notify user", kind="sys", est_s=1.0, deps=["g1"]),
    ]
    sched = schedule(tasks)
    ran = []
    ex = AmplExecutor(memory=mem, registry_runner=lambda t: (ran.append(t.id) is None, "ok"))
    out = ex.execute_schedule(tasks, sched)
    assert out["success"] is True
    assert ran == ["g1", "s1"]
