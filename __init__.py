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

Configuration — three sources, highest precedence first:
1. Hermes settings: ``plugins.entries.subagent-affinity.settings.<key>``, read
   through ``ctx.get_config`` (hermes_cli/plugins_context.py:221) and editable
   with ``hermes plugins config subagent-affinity``.
2. ``config.yaml`` next to this file — flat ``key: value`` lines, lists as
   ``[a, b]`` or one ``- item`` per line, ``#`` comments. No nested YAML.
3. Built-in defaults: the session header only. With no route configured the
   plugin stays idle and warns once at load.
Keys: ``base_url`` (list or single string; prefix match), ``providers`` (list or
single string; name match), ``header`` (string). Resolved once at register();
after editing, reload (disable/enable or gateway restart).

Predicate — why not every truthy ``task_id``:
- ``agent/turn_context.py`` ``_bind_turn_identity``:770:
  ``effective_task_id = task_id or str(uuid.uuid4())`` — a plain parent turn gets
  a FRESH uuid per turn, so keying on any truthy task_id would churn the parent's
  prompt cache and re-pin it every turn.
- ``agent/subagents/child_run.py``:1051: a delegate child runs with
  ``child_task_id = subagent_id or f"subagent-{task_index}-{hex8}"`` — unique per
  child, fixed for the child's whole run (passed on every API call, :1187).
  Hence the ``sa-`` / ``subagent-`` shape test below.

Scope: the header half only. The body ``prompt_cache_key`` stays shared; on a
LiteLLM + llama.cpp stack the router pin is what drives spread. Retire this
plugin once upstream PR #176751 (``subagent_cache_scope: own``) merges and is
enabled — both write the same header; this plugin is the later writer, so
overlap is duplication, not conflict.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

logger = logging.getLogger("plugins.subagent-affinity")

PREFIX = "sub-"
CHILD_TASK_PREFIXES = ("sa-", "subagent-")
CONFIG_FILENAME = "config.yaml"
DEFAULT_HEADER = "x-litellm-session-id"
_CONFIG_KEYS = ("header", "providers", "base_url")
_LOG_CAP = 64

# Resolved at register(); tests may assign directly.
_CFG: dict = {"header": DEFAULT_HEADER, "providers": (), "base_urls": ()}
_logged: set = set()
_lock = threading.Lock()


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _strip_comment(line: str) -> str:
    if line.lstrip().startswith("#"):
        return ""
    idx = line.find(" #")
    return line if idx < 0 else line[:idx]


def _parse_flat_yaml(text: str) -> dict:
    """Flat subset: ``key: value`` lines, ``- item`` rows, ``#`` comments."""
    out: dict = {}
    current = None
    for raw in text.splitlines():
        line = _strip_comment(raw).strip()
        if not line:
            continue
        if line[:1] == "-" and (len(line) < 2 or line[1] in " \t"):
            item = _unquote(line[1:])
            if item and current is not None:
                cur = out.get(current)
                if isinstance(cur, list):
                    cur.append(item)
                elif cur in (None, ""):
                    out[current] = [item]
                else:
                    out[current] = [cur, item]
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        current = key.strip()
        out[current] = value.strip()
    return out


def _as_tuple(value) -> tuple:
    """Normalize a scalar, inline list or block list to a tuple of strings."""
    if value is None:
        return ()
    if isinstance(value, str):
        s = value.strip()
        if s.startswith("[") and s.endswith("]"):
            value = s[1:-1].split(",")
        else:
            value = [s]
    if isinstance(value, (list, tuple)):
        return tuple(_unquote(str(item)) for item in value if _unquote(str(item)))
    return ()


def _load_repo_config() -> dict:
    path = Path(__file__).resolve().parent / CONFIG_FILENAME
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    parsed = _parse_flat_yaml(text)
    out: dict = {}
    for key in _CONFIG_KEYS:
        raw = parsed.get(key)
        if raw is None or (isinstance(raw, str) and raw == ""):
            continue  # bare `key:` with no items -> unset
        out[key] = raw
    return out


def _resolve_config(ctx, repo=None) -> dict:
    """Settings tree > repo config.yaml > defaults. Never raises."""
    if repo is None:
        repo = _load_repo_config()
    header = DEFAULT_HEADER
    providers: tuple = ()
    base_urls: tuple = ()
    getter = getattr(ctx, "get_config", None) if ctx is not None else None
    for key in _CONFIG_KEYS:
        value = None
        if callable(getter):
            try:
                value = getter(key, None)
            except Exception:  # fail-open: an unreadable settings tree must not brick load
                value = None
        if value is None or (isinstance(value, (list, tuple, str)) and not value):
            value = repo.get(key)
        if key == "header":
            if isinstance(value, str) and value.strip():
                header = value.strip()
        elif key == "providers":
            providers = _as_tuple(value)
        else:
            base_urls = _as_tuple(value)
    return {"header": header, "providers": providers, "base_urls": base_urls}


def _is_child_task(task_id: object) -> bool:
    """True for delegate-child task ids (subagent_id or the unique fallback)."""
    return isinstance(task_id, str) and task_id.startswith(CHILD_TASK_PREFIXES)


def _matches_route(provider: object, base_url: object) -> bool:
    """True for a configured route: named provider, or matching base_url prefix."""
    if not _CFG["providers"] and not _CFG["base_urls"]:
        return False
    if isinstance(provider, str) and provider in _CFG["providers"]:
        return True
    base = str(base_url or "").rstrip("/")
    return bool(base) and any(base.startswith(u.rstrip("/")) for u in _CFG["base_urls"])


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
    header = _CFG["header"]
    headers = request.get("extra_headers")
    existing = None
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == header.lower():
                existing = str(v)
                break
    if existing == key:
        return None  # already ours (retry / re-entry): abstain, no trace churn

    new_request = dict(request)
    new_request["extra_headers"] = _rebuild_headers(headers, header, key)

    with _lock:
        if task_id not in _logged and len(_logged) < _LOG_CAP:
            _logged.add(task_id)
            logger.info("[subagent-affinity] %s -> %s", task_id, key)

    return {"request": new_request, "source": "subagent-affinity", "reason": f"child {task_id}"}


def register(ctx):
    """Resolve configuration once, then wire the middleware into the chain."""
    _CFG.clear()
    _CFG.update(_resolve_config(ctx))
    if not _CFG["providers"] and not _CFG["base_urls"]:
        logger.warning(
            "[subagent-affinity] no base_url/providers configured — staying idle "
            "until configured (config.yaml or plugins.entries.subagent-affinity.settings)"
        )
    handle = ctx.register_middleware("llm_request", split_children)
    logger.info(
        "[subagent-affinity] registered llm_request middleware (header %s, providers %s, base_urls %s)",
        _CFG["header"],
        ", ".join(sorted(_CFG["providers"])) or "-",
        ", ".join(_CFG["base_urls"]) or "-",
    )
    return handle
