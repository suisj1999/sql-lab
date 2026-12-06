"""A one-shot summary of the configuration.

Printed when the server starts, so it is obvious at a glance which ``.env``
file is in play, whether the API key was found, and what the tool is
allowed to talk to.
"""

from __future__ import annotations

from . import config
from .dialects import DIALECTS
from .llm import llm_status


def summary() -> list[str]:
    """Return the lines of the startup self-check.

    Returns:
        One line per checked item, ready to print.
    """
    lines: list[str] = []
    sources = config.env_sources()
    lines.append(f"  .env        {sources[0] if sources else '(none found)'}")
    lines.append(f"  model       {config.load_settings()['llm'].get('model')}")
    status = llm_status()
    lines.append(
        f"  api key     {'present' if status['configured'] else 'MISSING'}"
    )
    connections = config.load_connections()
    names = ", ".join(str(c.get("name", "")) for c in connections) or "none"
    lines.append(f"  connections {len(connections)} ({names})")
    lines.append(f"  dialects    {' '.join(sorted(DIALECTS))}")
    return lines
