"""Registry for short, deterministic, read-only tools."""

import hashlib


def text_digest(arguments):
    if set(arguments) != {"text"} or type(arguments["text"]) is not str:
        raise ValueError("expected a text string")
    data = arguments["text"].encode("utf-8")
    if len(data) > 16_384:
        raise ValueError("text exceeds 16384 bytes")
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


TOOLS = {"text_digest": text_digest}
