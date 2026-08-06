#!/usr/bin/env python3
"""Work around DNSE server bug: unescaped JSON object inside ``metadata`` string field."""
from __future__ import annotations

import json
import re

# e.g. "metadata": "{"key":"val"}" instead of "metadata": "{\"key\":\"val\"}"
_RE_UNESCAPED_METADATA = re.compile(r'"metadata":\s*"(\{.*?\})"', re.DOTALL)


def sanitize_metadata_json(text: str) -> str:
    """Re-encode embedded metadata objects so ``json.loads`` succeeds."""
    if not text or "metadata" not in text:
        return text
    return _RE_UNESCAPED_METADATA.sub(lambda m: '"metadata": ' + json.dumps(m.group(1)), text)


__all__ = ["sanitize_metadata_json"]
