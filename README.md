# subagent-affinity

A small [Hermes Agent](https://hermes-agent.nousresearch.com) plugin that gives every background subagent its own session with your LiteLLM proxy, so parallel subagents spread across your GPU machines instead of queueing behind one.

## Why

When Hermes delegates work to several subagents at once, every request used to carry the parent conversation's session id. LiteLLM reads that id and keeps a conversation on one backend — so all five subagents landed on the same machine and effectively ran one after another. A five-child batch on this machine took ~119 s that way; with each child on its own session, individual children finished in ~100–180 s and the proxy could use more than one machine.

## What it does

One `llm_request` middleware rewrites the session header per subagent (`x-litellm-session-id: sub-<child id>`), and only for children running on the configured LiteLLM route. The parent conversation keeps its own session id, so its caching and pinning stay untouched. If anything looks unexpected, the plugin abstains and the request goes out unchanged.

## Install

1. Copy this folder into your Hermes plugins directory — `%LOCALAPPDATA%\hermes\plugins\subagent-affinity` on Windows, `~/.hermes/plugins/subagent-affinity` elsewhere.
2. Enable it: `hermes plugins enable subagent-affinity`. The running gateway picks it up; no restart needed.
3. Check: `hermes plugins show subagent-affinity` should report **enabled**.

## Configure

Two constants at the top of `__init__.py`:

- `HEADER` — the session header your proxy reads (default `x-litellm-session-id`).
- `BASE_URL` and provider name — the route the plugin acts on (default `http://192.168.1.241:4000`, provider `litellm-local`). Requests on any other route pass through untouched.

## Verify

After enabling, dispatch a few subagents and watch your proxy's spend logs: each child should show its own `sub-…` session id, pinned to exactly one deployment, with children spread across more than one.

## Tests

`python test_split_children.py` — standard library only, no dependencies.

## Notes

- This is a stand-in for upstream PR [NousResearch/hermes-agent#176751](https://github.com/NousResearch/hermes-agent/pull/176751) (`subagent_cache_scope: own`). Once that merges, disable this plugin: `hermes plugins disable subagent-affinity`.
- Files: `plugin.yaml` (manifest), `__init__.py` (the middleware), `test_split_children.py` (unit tests).
