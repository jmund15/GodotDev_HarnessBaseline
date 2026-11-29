"""LiteLLM proxy hook: a Claude Code compaction request runs at its own reasoning effort and thinking budget.

opencode_sidecar.sh copies this file beside the proxy config when OC_COMPACTION_EFFORT or OC_COMPACTION_THINK_BUDGET
is set, and names it in `litellm_settings.callbacks`. On a request whose newest user turn carries Claude Code's
compaction instruction (a text block that opens with it), it adds `chat_template_kwargs.reasoning_effort` and `thinking_budget_tokens` to the upstream
body (llama-server reads both per request) and overwrites the top-level `reasoning_effort` the client set from the
dispatch's effort, since a server may read that field first (the Inkling engine does); every other request passes
unchanged. Each match prints one
`[compaction-hook]` line to the proxy log, so a run shows whether its compactions were reached.
"""
import json
import os
import sys

try:
    from litellm.integrations.custom_logger import CustomLogger
except ImportError:  # the proof imports compaction_overrides without litellm installed
    CustomLogger = object

# The instruction opens its own text block. The turn after a compaction carries a summary that can quote it mid-text,
# so a match anywhere in the turn would run that ordinary turn at the compaction effort.
OPENERS = ("critical: respond with text only", "your task is to create a detailed summary of the conversation")


def _newest_user_blocks(messages):
    for message in reversed(messages or []):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return [content]
            return [b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
    return []


def compaction_overrides(data, effort, budget):
    """The upstream-body additions for this request, or None when it is not a compaction."""
    blocks = _newest_user_blocks(data.get("messages"))
    if not any(b.lstrip().lower().startswith(OPENERS) for b in blocks):
        return None
    extra = {}
    if effort:
        extra["chat_template_kwargs"] = {"reasoning_effort": effort}
        extra["reasoning_effort"] = effort
    if budget:
        extra["thinking_budget_tokens"] = int(budget)
    return extra or None


class CompactionHook(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        extra = compaction_overrides(data, os.environ.get("OC_COMPACTION_EFFORT", ""),
                                     os.environ.get("OC_COMPACTION_THINK_BUDGET", ""))
        if extra:
            body = data.setdefault("extra_body", {}) or {}
            body.update(extra)
            data["extra_body"] = body
            print("[compaction-hook] compaction request: %s" % json.dumps(extra), file=sys.stderr, flush=True)
        return data


proxy_handler_instance = CompactionHook()
