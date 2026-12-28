import re
from typing import Any

GITHUB_TOKEN_PATTERN = r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}"
GITHUB_SECRET = re.compile(GITHUB_TOKEN_PATTERN)
GITHUB_SECRET_BYTES = re.compile(GITHUB_TOKEN_PATTERN.encode())


def contains_secret(value: Any, secrets: tuple[str, ...]) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and (
            GITHUB_SECRET.search(item) or any(secret in item for secret in secrets if secret)
        ):
            return True
        if isinstance(item, list | tuple):
            pending.extend(item)
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
    return False
