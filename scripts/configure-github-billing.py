#!/usr/bin/env python3
import getpass
from pathlib import Path

from aibm.github_setup import update_env_file


def main() -> int:
    username = input("GitHub username: ").strip()
    pat = getpass.getpass("GitHub PAT (hidden): ").strip()
    try:
        update_env_file(Path(".env"), username, pat)
    except (OSError, ValueError) as exc:
        print(f"Could not configure GitHub billing: {exc}")
        return 1
    print("GitHub billing credentials saved to .env with owner-only permissions.")
    print("Restart AIBM with: docker compose up -d --force-recreate aibm")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
