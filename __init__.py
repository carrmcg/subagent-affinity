"""subagent-affinity — per-child LiteLLM session ids for delegate_task children.

Every delegated child normally sends the parent conversation's session id in the
affinity header, so LiteLLM's router pins the whole tree to one deployment and
siblings serialize. This plugin rewrites the header per child at request time.

Mechanism (verified against the hermes-agent tree, 2026-12-30):
- Registered as ``llm_request`` middleware via ``ctx.register_middleware``
  (hermes_cli/plugins_context.py:1206); the manifest declares
  ``provides_middleware: [llm_request]``.
- ``apply_llm_request_middleware`` (agent/turn_api_request.py:177) fires per
  physical API attempt AFTER the core affinity merge and user-turn headers; a
  callback returning ``{"request": {...}}`` replaces the provider kwargs outright
  (hermes_cli/middleware.py ``_apply_request_chain``:74). Callbacks are isolated
  and fail open: a broken plugin logs a warning, the request goes out unmodified.
- Narrow-signature dispatch (hermes_cli/plugins_dispatch.py
  ``_hook_callback_kwargs``:331): only declared parameter names are passed, so
  the callback below documents exactly which payload fields it reads.

Predicate — why not every truthy ``task_id``:
- ``agent/turn_context.py`` ``_bind_turn_identity``:770:
  ``effective_task_id = task_id or str(uuid.uuid4())`` — a plain parent turn gets
  a FRESH uuid per turn, so keying on any truthy task_id would churn the parent's
  prompt cache and re-pin it every turn.
- ``agent/subagents/child_run.py``:1051: a delegate child runs with
  ``child_task_id = subagent_id or f"subagent-{task_index}-{hex8}"`` — unique per
  child, fixed for the child's whole run (passed on every API call, :1187).
  Hence the ``sa-`` / ``subagent-`` shape test below.

Scope: the header half only (``x-litellm-session-id``). The body
``prompt_cache_key`` stays shared; on a LiteLLM + llama.cpp stack the router pin
is what drives spread. Retire this plugin once upstream PR #176751 (provider-entry
``subagent_cache_scope: own``) merges and is enabled — both write the same header,
this plugin is the later writer, so overlap is duplication, not conflict.
"""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger("plugins.subagent-affinity")

HEADER = "x-litellm-session-id"
PREFIX = "sub-"
PROVIDERS = frozenset({"litellm-local"})
BASE_URLS = ("http://192.168.1.241:4000",)
CHILD_TASK_PREFIXES = ("sa-", "subagent-")
_LOG_CAP = 64

_logged: set[str] = set()
_lock = threading.Lock()


def _is_child_task(task_id: object) -> bool:
    """True for delegate-child task ids (subagent_id or the unique fallback)."""
    return isinstance(task_id, str) and task_id.startswith(CHILD_TASK_PREFIXES)


def _matches_route(provider: object, base_url: object) -> bool:
    """True for the configured LiteLLM route: named provider, or matching base_url."""
    if isinstance(provider, str) and provider in PROVIDERS:
        return True
    base = str(base_url or "").rstrip("/")
    return bool(base) and any(base.startswith(u) for u in BASE_URLS)


def _rebuild_headers(headers, key: str, value: str) -> dict:
    """Case-insensitive replace-or-append, copy-on-write like the core's _set_extra_header."""
    out: dict = {}
    replaced = False
    for k, v in dict(headers or {}).items():
        if str(k).lower() == key.lower():
            if not replaced:
                out[key] = value
                replaced = True
            continue
        out[k] = v
    if not replaced:
        out[key] = value
    return out


def split_children(request=None, task_id=None, provider=None, base_url=None):
    """Rewrite the session-affinity header for delegate children only.

    Returns ``{"request": ...}`` (payload replacement, traced by the middleware
    chain) or ``None`` (abstain — parent turns, other routes, already-ours).
    """
    if not isinstance(request, dict):
        return None
    if not _is_child_task(task_id) or not _matches_route(provider, base_url):
        return None

    key = PREFIX + task_id
    headers = request.get("extra_headers")
    existing = None
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == HEADER.lower():
                existing = str(v)
                break
    if existing == key:
        return None  # already ours (retry / re-entry): abstain, no trace churn

    new_request = dict(request)
    new_request["extra_headers"] = _rebuild_headers(headers, HEADER, key)

    with _lock:
        if task_id not in _logged and len(_logged) < _LOG_CAP:
            _logged.add(task_id)
            logger.info("[subagent-affinity] %s -> %s", task_id, key)

    return {"request": new_request, "source": "subagent-affinity", "reason": f"child {task_id}"}


def register(ctx):
    """Wire the middleware into the llm_request chain at plugin load."""
    handle = ctx.register_middleware("llm_request", split_children)
    logger.info(
        "[subagent-affinity] registered llm_request middleware (header %s, providers %s)",
        HEADER, ", ".join(sorted(PROVIDERS)),
    )
    return handle
