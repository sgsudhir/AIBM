import os
import re
import tempfile
from pathlib import Path

USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,39}$")


def update_env_file(path: Path, username: str, pat: str) -> None:
    if path.is_symlink():
        raise ValueError(".env must not be a symbolic link")
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("Enter a valid GitHub username")
    if not pat or any(character in pat for character in "\r\n"):
        raise ValueError("PAT must be non-empty and contain no newline")

    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    replacements = {
        "AIBM_GITHUB_USERNAME": username,
        "AIBM_GITHUB_PAT": pat,
    }
    output: list[str] = []
    written: set[str] = set()
    for line in existing:
        key, separator, _value = line.partition("=")
        if separator and key in replacements:
            if key not in written:
                output.append(f"{key}={replacements[key]}")
                written.add(key)
        else:
            output.append(line)
    for key, value in replacements.items():
        if key not in written:
            output.append(f"{key}={value}")

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".env.", dir=path.parent, text=True)
    temporary_path = Path(temporary_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as env_file:
            env_file.write("\n".join(output) + "\n")
            env_file.flush()
            os.fsync(env_file.fileno())
        os.replace(temporary_path, path)
        os.chmod(path, 0o600)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise
