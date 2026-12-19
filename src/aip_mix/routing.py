"""Explicit mix-route selection.

The route axis (``mix_route``) is deliberately explicit: a job must say which
production route it is, instead of inferring it from missing arguments. This
open-source core ships exactly one route:

* ``finished_mix`` -- a finished stereo accompaniment plus one or two vocal
  takes. Phrase balance, backing ducking, one shared space bus and the master
  chain are applied to that combination.

Keeping the axis explicit means a future route can be added without silently
changing the meaning of existing plans.
"""
from __future__ import annotations

from typing import Any

ROUTE_FINISHED_MIX = "finished_mix"
ALLOWED_ROUTES = (ROUTE_FINISHED_MIX,)


def normalize_route(value: Any) -> str | None:
    """Accept ``finished_mix``/``finished-mix``; anything else is invalid."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace("-", "_")
    return text if text in ALLOWED_ROUTES else None


def validate_mix_route(raw: Any, *, required: bool = True,
                       location: str = "mix_route") -> tuple[str | None, list[str]]:
    if raw is None:
        if required:
            return None, [f"缺少 {location}；必须是 finished_mix"]
        return None, []
    route = normalize_route(raw)
    if route is None:
        return None, [
            f"{location}={raw!r} 非法；当前开源核心只支持 finished_mix"
            "（命令行可写 finished-mix）"
        ]
    return route, []
