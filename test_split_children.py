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
HDR = mod.HEADER
BASE = "http://192.168.1.241:4000"

checks = 0


def check(name, cond):
    global checks
    checks += 1
    assert cond, name
    print(f"ok  {name}")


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
    def __init__(self):
        self.calls = []

    def register_middleware(self, kind, cb):
        self.calls.append((kind, cb))
        return "handle"


ctx = FakeCtx()
mod.register(ctx)
check(
    "registers llm_request",
    bool(ctx.calls) and ctx.calls[0][0] == "llm_request" and ctx.calls[0][1] is split_children,
)

print(f"\n{checks} checks passed")
