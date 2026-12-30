"""Stdlib unit tests for the subagent-affinity middleware (dev only; not installed).

Run: python test_split_children.py   (from this directory; stdlib only)
"""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "subagent_affinity", Path(__file__).parent / "__init__.py"
)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)
split_children = mod.split_children

PARENT_UUID = "3f9b1c2e-8a4d-4e7f-9c11-0d5a6b7e8f90"
CHILD_A = "sa-0-e2039c13"
CHILD_B = "subagent-3-ab12cd34"
HDR = mod.DEFAULT_HEADER
BASE = "http://192.168.1.241:4000"

checks = 0


def check(name, cond):
    global checks
    checks += 1
    assert cond, name
    print(f"ok  {name}")


def set_cfg(header=HDR, providers=("litellm-local",), base_urls=(BASE,)):
    mod._CFG.clear()
    mod._CFG.update({"header": header, "providers": tuple(providers), "base_urls": tuple(base_urls)})


set_cfg()

# 1 — child rewrites, keeps sibling headers, original untouched
req = {"extra_headers": {HDR: "local-7205-root", "x-other": "keep"}, "messages": []}
out = split_children(request=req, task_id=CHILD_A, provider="litellm-local", base_url=BASE)
check("child sa- rewrites", bool(out) and out["request"]["extra_headers"][HDR] == "sub-" + CHILD_A)
check("other headers preserved", out["request"]["extra_headers"].get("x-other") == "keep")
check("original request untouched", req["extra_headers"][HDR] == "local-7205-root")

# 2 — subagent- fallback shape rewrites too
out = split_children(request={"messages": []}, task_id=CHILD_B, provider="litellm-local", base_url=BASE)
check("subagent- fallback rewrites", bool(out) and out["request"]["extra_headers"][HDR] == "sub-" + CHILD_B)

# 3 — parent-side ids abstain
check(
    "parent uuid4 abstains",
    split_children(request={"messages": []}, task_id=PARENT_UUID, provider="litellm-local", base_url=BASE) is None,
)
check("missing task_id abstains", split_children(request={"messages": []}, provider="litellm-local", base_url=BASE) is None)

# 4 — route matching
check(
    "foreign provider abstains",
    split_children(request={}, task_id=CHILD_A, provider="openai", base_url="https://api.openai.com/v1") is None,
)
check(
    "empty provider, matching base_url rewrites",
    split_children(request={}, task_id=CHILD_A, provider="", base_url=BASE + "/v1") is not None,
)

# 5 — case-insensitive replacement, no duplicate key
req = {"extra_headers": {"X-Litellm-Session-Id": "old-value"}}
out = split_children(request=req, task_id=CHILD_A, provider="litellm-local", base_url=BASE)
eh = out["request"]["extra_headers"]
check("case-insensitive replace", len(eh) == 1 and eh[HDR] == "sub-" + CHILD_A)

# 6 — idempotent abstain when the value is already ours
req = {"extra_headers": {HDR: "sub-" + CHILD_A}}
check(
    "already-ours abstains",
    split_children(request=req, task_id=CHILD_A, provider="litellm-local", base_url=BASE) is None,
)

# 7 — junk request abstains
check("non-dict request abstains", split_children(request="oops", task_id=CHILD_A, provider="litellm-local", base_url=BASE) is None)

# 8 — register() wires the right kind and callback
class FakeCtx:
    def __init__(self, settings=None, boom=False):
        self.calls = []
        self.settings = settings or {}
        self.boom = boom

    def register_middleware(self, kind, cb):
        self.calls.append((kind, cb))
        return "handle"

    def get_config(self, key, default=None):
        if self.boom:
            raise RuntimeError("settings tree unreadable")
        return self.settings.get(key, default)


ctx = FakeCtx()
mod.register(ctx)
check(
    "registers llm_request",
    bool(ctx.calls) and ctx.calls[0][0] == "llm_request" and ctx.calls[0][1] is split_children,
)
check("register resolves repo config.yaml", bool(mod._CFG["base_urls"]) and mod._CFG["header"] == HDR)

# 9 — flat YAML parser: comments, block lists, inline lists, quotes, unknown keys
parsed = mod._parse_flat_yaml(
    "# leading comment\n"
    "header: x-custom-session   # trailing comment\n"
    "providers:\n"
    "  - litellm-local\n"
    "  - other\n"
    "base_url: [http://a:4000, 'http://b:4000']\n"
    "unknown: ignore-me\n"
)
check("parser: comment + quoted scalar", parsed.get("header") == "x-custom-session")
check("parser: block list", parsed.get("providers") == ["litellm-local", "other"])
check("parser: inline list kept as string", isinstance(parsed.get("base_url"), str))
check("parser: unknown keys retained raw", parsed.get("unknown") == "ignore-me")
check("parser: inline list normalizes", mod._as_tuple(parsed.get("base_url")) == ("http://a:4000", "http://b:4000"))
check("parser: quoted item unquotes", mod._as_tuple(["'http://b:4000'", "http://a:4000"]) == ("http://b:4000", "http://a:4000"))
check("parser: scalar wraps to one item", mod._as_tuple("http://a:4000") == ("http://a:4000",))
check("parser: None/empty normalize", mod._as_tuple(None) == () and mod._as_tuple("") == ())

# 10 — precedence: settings tree > repo config.yaml > defaults
repo = {"base_url": ["http://repo:4000"], "providers": ["repo-prov"]}
resolved = mod._resolve_config(FakeCtx(settings={"providers": ["from-settings"]}), repo=repo)
check("settings beat repo file", resolved["providers"] == ("from-settings",))
check("repo file fills unset keys", resolved["base_urls"] == ("http://repo:4000",))
check("default header when unset", resolved["header"] == HDR)
resolved = mod._resolve_config(FakeCtx(settings={"header": "", "providers": []}), repo=repo)
check("empty settings values fall back to repo", resolved["providers"] == ("repo-prov",))
resolved = mod._resolve_config(FakeCtx(boom=True), repo=repo)
check("unreadable settings tree fails open to repo", resolved["providers"] == ("repo-prov",))
resolved = mod._resolve_config(None, repo={})
check("nothing configured -> idle defaults", resolved["providers"] == () and resolved["base_urls"] == () and resolved["header"] == HDR)

# 11 — unconfigured route abstains
set_cfg(providers=(), base_urls=())
check(
    "unconfigured abstains",
    split_children(request={}, task_id=CHILD_A, provider="litellm-local", base_url=BASE) is None,
)

# 12 — configured header is honoured
set_cfg(header="x-custom-session")
out = split_children(request={"messages": []}, task_id=CHILD_A, provider="litellm-local", base_url=BASE)
check(
    "custom header used",
    bool(out) and out["request"]["extra_headers"]["x-custom-session"] == "sub-" + CHILD_A,
)

set_cfg()

# 13 — register with a settings-bearing ctx: settings win over the repo file
ctx2 = FakeCtx(settings={"base_url": ["http://settings:4000"]})
mod.register(ctx2)
check("register: settings beat repo file", mod._CFG["base_urls"] == ("http://settings:4000",))

print(f"\n{checks} checks passed")
