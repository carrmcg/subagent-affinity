![subagent-affinity banner](assets/banner.png)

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

Three sources, highest precedence first:

1. Hermes settings — `plugins.entries.subagent-affinity.settings.<key>`, editable with `hermes plugins config subagent-affinity`.
2. `config.yaml` next to `__init__.py` — flat `key: value` lines, lists as `[a, b]` or one `- item` per line, `#` comments. Nested YAML is not parsed.
3. Built-in defaults: the session header only. With no route configured the plugin stays idle and warns once at load.

Keys (all optional):

| key | type | meaning |
| --- | --- | --- |
| `base_url` | list or string | proxy address(es); a child matches when its `base_url` starts with one of them |
| `providers` | list or string | provider name(s) that also match — either match is enough |
| `header` | string | session header the proxy reads (default `x-litellm-session-id`) |

The shipped `config.yaml` carries this machine's values as a worked example. Configuration is resolved once at plugin load — after editing it, reload with `hermes plugins disable subagent-affinity && hermes plugins enable subagent-affinity` (or a gateway restart).

## Verify

After enabling, dispatch a few subagents and watch your proxy's spend logs: each child should show its own `sub-…` session id, pinned to exactly one deployment, with children spread across more than one.

## Tests

`python test_split_children.py` — standard library only, no dependencies.

## Notes

- This is a stand-in for upstream PR [NousResearch/hermes-agent#176751](https://github.com/NousResearch/hermes-agent/pull/176751) (`subagent_cache_scope: own`). Once that merges, disable this plugin: `hermes plugins disable subagent-affinity`.
- Files: `plugin.yaml` (manifest), `__init__.py` (the middleware), `test_split_children.py` (unit tests).
