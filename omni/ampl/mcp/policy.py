from __future__ import annotations

import json
import random
from dataclasses import dataclass
from typing import Any

from omni.ampl.mcp.affordance import ToolSpec
from omni.ampl.mcp.memory import AppModelMemory
from omni.ampl.mcp.state import UIState
from omni.llm.client import LLMClient


@dataclass(frozen=True)
class RankedTool:
    tool: ToolSpec
    score: float
    llm_prior: float
    beta_value: float
    skill_match: float
    n_obs: int
    beta_mean: float


def _llm_top5_prior(
    task: str,
    tools: list[ToolSpec],
    llm: LLMClient | None,
) -> dict[str, float]:
    n = len(tools)
    if n == 0:
        return {}
    uniform = {t.name: 1.0 / n for t in tools}
    if llm is None or getattr(llm, "is_mock", True):
        return uniform

    names = [f"{t.name} ({t.label})" for t in tools[:40]]
    prompt = (
        f"Task: {task}\n"
        f"Controls: {', '.join(names)}\n"
        'Return JSON {"top": ["tool_name", ...]} with at most 5 best control tool names.'
    )
    try:
        res = llm.complete(prompt, params={"temperature": 0.1}, fmt="json", think=False, use_cache=False)
        parsed = json.loads(res.text)
        top_list = parsed.get("top") if isinstance(parsed, dict) else None
        if not isinstance(top_list, list) or not top_list:
            return uniform
        priors = {t.name: 0.05 for t in tools}
        for idx, raw_name in enumerate(top_list[:5]):
            nm = str(raw_name).strip()
            if nm in priors:
                priors[nm] = max(0.2, 1.0 - 0.15 * idx)
        return priors
    except Exception:
        return uniform


def rank_tools(
    task: str,
    state: UIState,
    tools: list[ToolSpec],
    memory: AppModelMemory,
    llm: LLMClient | None = None,
    rng: random.Random | None = None,
) -> list[RankedTool]:
    """Rank candidate tools by 0.4*LLM_prior + 0.4*Beta + 0.2*skill_match."""
    if not tools:
        return []
    gen = rng or random.Random(7)
    sig = state.signature()
    priors = _llm_top5_prior(task, tools, llm)
    skill = memory.get_skill(state.app, task.strip().lower(), promoted_only=True)
    skill_targets = {str(s.get("tool", "")) for s in (skill.steps if skill else [])}

    ranked: list[RankedTool] = []
    for tool in tools:
        alpha, beta, n_obs = memory.action_posterior(state.app, sig, tool.name)
        beta_mean = alpha / (alpha + beta)
        beta_val = gen.betavariate(alpha, beta) if n_obs < 3 else beta_mean
        sk = 1.0 if tool.name in skill_targets else 0.0
        llm_p = priors.get(tool.name, 1.0 / len(tools))
        score = 0.4 * llm_p + 0.4 * beta_val + 0.2 * sk
        ranked.append(
            RankedTool(
                tool=tool,
                score=score,
                llm_prior=llm_p,
                beta_value=beta_val,
                skill_match=sk,
                n_obs=n_obs,
                beta_mean=beta_mean,
            )
        )
    ranked.sort(key=lambda item: item.score, reverse=True)
    return ranked
