from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from omni.ampl.mcp.affordance import ToolSpec, generate_tools
from omni.ampl.mcp.locator import LocatorQuery, locate
from omni.ampl.mcp.memory import AppModelMemory
from omni.ampl.mcp.policy import rank_tools
from omni.ampl.mcp.risk import classify_risk
from omni.ampl.mcp.state import UIState, capture_ui_state
from omni.desktop.tracker import AtspiTracker
from omni.llm.client import LLMClient
from omni.multimodel import MultiModelRuntime

_TOK_RE = re.compile(r"[a-z0-9]+")


@dataclass
class OperateResult:
    success: bool
    steps: int
    interrupted: bool = False
    interrupt_reason: str = ""
    needs_input: dict[str, Any] | None = None
    state_sig: str = ""
    verified: bool = False
    trace: list[dict[str, Any]] = field(default_factory=list)


def _interrupt(
    reason: str,
    prompt: str,
    steps: int,
    state_sig: str,
    trace: list[dict[str, Any]],
    choices: list[dict[str, Any]] | None = None,
    action: str = "",
) -> OperateResult:
    return OperateResult(
        success=False,
        steps=steps,
        interrupted=True,
        interrupt_reason=reason,
        needs_input={
            "reason": reason,
            "prompt": prompt,
            "action": action,
            "choices": choices or [],
        },
        state_sig=state_sig,
        verified=False,
        trace=trace,
    )


def _verify_step(
    task: str,
    before: UIState,
    after: UIState,
    multimodel: MultiModelRuntime | None = None,
) -> tuple[bool, bool]:
    """Return (step_progressed, task_satisfied)."""
    diff = before.diff(after)
    if multimodel is not None and multimodel.live:
        assessed = multimodel.assess(task, f"app={after.app} window={after.window} focus={after.focus}")
        if isinstance(assessed, dict) and assessed.get("satisfied") is True:
            return True, True

    task_tokens = {t for t in _TOK_RE.findall(task.lower()) if len(t) >= 3}
    win_tokens = set(_TOK_RE.findall((after.window or "").lower()))
    if task_tokens and task_tokens <= win_tokens and diff.changed:
        return True, True

    return diff.changed, False


def _execute_tool_action(
    tool: ToolSpec,
    target_name: str,
    target_role: str,
    text_value: str,
    tracker: AtspiTracker | None,
    key_sender: Callable[[str], bool] | None = None,
) -> tuple[bool, str]:
    if tracker is not None:
        if tool.kind == "type":
            ok, msg = tracker.type_into(text_value or "", name=target_name or None)
            if ok:
                return True, msg
        else:
            ok, msg = tracker.click(target_name, role=target_role or None)
            if ok:
                return True, msg

    # Fallback: menu accelerator key via ydotool / injected key_sender (no raw coordinates)
    if key_sender is not None and target_name:
        if key_sender(f"Alt+{target_name[0].lower()}"):
            return True, f"accelerator Alt+{target_name[0].lower()}"
    return False, "no accessible action or key accelerator succeeded"


def operate(
    task: str,
    app: str,
    tracker: AtspiTracker | None = None,
    memory: AppModelMemory | None = None,
    llm: LLMClient | None = None,
    multimodel: MultiModelRuntime | None = None,
    max_steps: int = 12,
    autonomy: str = "ask-risky",
    text_input: str = "",
    state_observer: Callable[[], UIState] | None = None,
    key_sender: Callable[[str], bool] | None = None,
    preapproved: bool = False,
) -> OperateResult:
    """Observe-locate-gate-act-verify MCP loop over the accessibility tree."""
    mem = memory or AppModelMemory()
    observe = state_observer or (lambda: capture_ui_state(tracker, window=app))
    sig_counts: dict[str, int] = {}
    trace: list[dict[str, Any]] = []
    goal_key = task.strip().lower()

    promoted_skill = mem.get_skill(app, goal_key, promoted_only=True)
    skill_steps = list(promoted_skill.steps) if promoted_skill else []
    skill_idx = 0

    for step_num in range(1, max_steps + 1):
        state = observe()
        sig = state.signature()
        mem.record_state(app, sig, state.window, len(state.nodes))

        sig_counts[sig] = sig_counts.get(sig, 0) + 1
        if sig_counts[sig] >= 3:
            return _interrupt(
                "no_progress",
                f"No UI progress after {sig_counts[sig]} observations of the same state.",
                step_num - 1,
                sig,
                trace,
            )

        if state.has_dialog_or_alert():
            return _interrupt(
                "unexpected_dialog",
                f"Unexpected dialog or alert in {app}: {state.window}",
                step_num - 1,
                sig,
                trace,
            )

        if state.focus and classify_risk(state.focus) == "credential":
            return _interrupt(
                "credential_focused",
                f"Credential or verification control focused ({state.focus}). Please complete manually.",
                step_num - 1,
                sig,
                trace,
            )

        tools = generate_tools(state)
        if not tools:
            return _interrupt(
                "no_controls",
                f"No accessible interactive controls found in {app}.",
                step_num - 1,
                sig,
                trace,
            )

        chosen_tool: ToolSpec | None = None
        step_text = text_input

        if skill_idx < len(skill_steps):
            sk_step = skill_steps[skill_idx]
            target_label = str(sk_step.get("label") or "")
            for t in tools:
                if t.name == sk_step.get("tool") or (target_label and t.label == target_label):
                    chosen_tool = t
                    break
            if sk_step.get("kind") == "type":
                step_text = text_input or str(sk_step.get("text") or "").replace("{slot}", text_input)
            skill_idx += 1

        if chosen_tool is None:
            ranked = rank_tools(task, state, tools, mem, llm=llm)
            top_ranked = ranked[0]
            if top_ranked.n_obs >= 3 and top_ranked.beta_mean < 0.35:
                return _interrupt(
                    "low_posterior",
                    f"Action {top_ranked.tool.name} has low success rate ({top_ranked.beta_mean:.2f} over {top_ranked.n_obs} tries).",
                    step_num - 1,
                    sig,
                    trace,
                    action=top_ranked.tool.name,
                )
            chosen_tool = top_ranked.tool

        # Locator grounding
        loc_q = LocatorQuery(
            name=str(chosen_tool.locator.get("name", chosen_tool.label)),
            role=str(chosen_tool.locator.get("role", chosen_tool.role)),
            parent_name=str(chosen_tool.locator.get("parent_name", "")),
            sibling_names=tuple(chosen_tool.locator.get("sibling_names", ())),
        )
        loc_res = locate(loc_q, state.nodes)
        if loc_res.ambiguous or loc_res.node is None:
            choices = [
                {"label": f"{n.role}: {n.name}", "value": n.name}
                for n, _sc in loc_res.candidates
                if n.name
            ]
            return _interrupt(
                "ambiguous_locator",
                f"Ambiguous control for '{loc_q.name}' in {app}.",
                step_num - 1,
                sig,
                trace,
                choices=choices,
                action=chosen_tool.name,
            )

        # Risk gate
        if chosen_tool.risk == "credential":
            return _interrupt(
                "credential_control",
                f"Control '{loc_res.node.name or loc_res.node.role}' requires credential/verification input.",
                step_num - 1,
                sig,
                trace,
                action=chosen_tool.name,
            )

        needs_confirm = (
            chosen_tool.risk == "consequential"
            or (autonomy == "ask-always" and chosen_tool.risk != "read-only")
        )
        if needs_confirm and not preapproved and not mem.has_standing_approval(app, chosen_tool.name):
            return _interrupt(
                "consequential_action",
                f"Approve {chosen_tool.risk} action '{loc_res.node.name}' ({chosen_tool.name})?",
                step_num - 1,
                sig,
                trace,
                action=chosen_tool.name,
            )

        t0 = time.monotonic()
        ok, msg = _execute_tool_action(
            chosen_tool,
            loc_res.node.name,
            loc_res.node.role,
            step_text,
            tracker,
            key_sender=key_sender,
        )
        elapsed = time.monotonic() - t0

        after_state = observe()
        after_sig = after_state.signature()
        progressed, satisfied = _verify_step(task, state, after_state, multimodel=multimodel)
        step_ok = ok and progressed

        mem.record_transition(app, sig, chosen_tool.name, after_sig, step_ok, latency_s=elapsed)
        trace.append(
            {
                "tool": chosen_tool.name,
                "kind": chosen_tool.kind,
                "label": loc_res.node.name,
                "text": step_text if chosen_tool.kind == "type" else "",
                "ok": step_ok,
                "msg": msg,
            }
        )

        if after_state.has_dialog_or_alert():
            return _interrupt(
                "unexpected_dialog",
                f"Unexpected dialog appeared after '{loc_res.node.name}': {after_state.window}",
                step_num,
                after_sig,
                trace,
                action=chosen_tool.name,
            )

        if satisfied or (step_ok and step_num == 1 and chosen_tool.kind == "click" and len(tools) == 1):
            mem.induce_skill(app, goal_key, trace, preconds=sig, postconds=after_sig, verified=True)
            if promoted_skill is not None:
                mem.record_skill_outcome(app, goal_key, True)
            return OperateResult(
                success=True,
                steps=step_num,
                state_sig=after_sig,
                verified=True,
                trace=trace,
            )

    # Max steps reached: check if final state progressed and no failure
    if promoted_skill is not None:
        mem.record_skill_outcome(app, goal_key, False)
    return OperateResult(
        success=False,
        steps=max_steps,
        interrupted=False,
        state_sig=observe().signature(),
        verified=False,
        trace=trace,
    )
