from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from omni.ampl.mcp.state import UINode

_TOK_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOK_RE.findall((text or "").lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def name_similarity(old_name: str, new_name: str) -> float:
    a = (old_name or "").strip().lower()
    b = (new_name or "").strip().lower()
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    ta = _tokens(a)
    tb = _tokens(b)
    if ta and tb and ta <= tb:
        return 0.95
    seq = 0.8 * SequenceMatcher(None, a, b).ratio()
    jac = _jaccard(ta, tb)
    return max(seq, jac)


@dataclass(frozen=True)
class LocatorQuery:
    name: str
    role: str = ""
    parent_name: str = ""
    sibling_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class LocatorResult:
    node: UINode | None
    score: float
    margin: float
    ambiguous: bool
    candidates: tuple[tuple[UINode, float], ...] = ()


def score_node(query: LocatorQuery, node: UINode) -> float:
    n_sim = name_similarity(query.name, node.name)
    r_eq = 1.0 if (not query.role or query.role.lower() == node.role.lower()) else 0.0
    if not query.parent_name and not node.parent_name:
        p_sim = 1.0
    else:
        p_sim = name_similarity(query.parent_name, node.parent_name)
    if not query.sibling_names and not node.sibling_names:
        s_jac = 1.0
    else:
        s_jac = _jaccard(
            {s.strip().lower() for s in query.sibling_names if s.strip()},
            {s.strip().lower() for s in node.sibling_names if s.strip()},
        )
    return 0.5 * n_sim + 0.2 * r_eq + 0.2 * p_sim + 0.1 * s_jac


def locate(
    query: LocatorQuery,
    nodes: list[UINode],
    min_score: float = 0.60,
    min_margin: float = 0.08,
) -> LocatorResult:
    if not nodes:
        return LocatorResult(node=None, score=0.0, margin=0.0, ambiguous=True, candidates=())

    scored = [(node, score_node(query, node)) for node in nodes]
    scored.sort(key=lambda item: item[1], reverse=True)
    best_node, best_score = scored[0]
    second_score = scored[1][1] if len(scored) >= 2 else 0.0
    margin = best_score - second_score if len(scored) >= 2 else 1.0

    if best_score < min_score or margin < min_margin:
        return LocatorResult(
            node=None,
            score=best_score,
            margin=margin,
            ambiguous=True,
            candidates=tuple(scored[:3]),
        )
    return LocatorResult(
        node=best_node,
        score=best_score,
        margin=margin,
        ambiguous=False,
        candidates=tuple(scored[:3]),
    )
