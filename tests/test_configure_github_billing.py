from pathlib import Path

import pytest

from aibm.github_setup import update_env_file


def test_update_env_file_preserves_other_settings_and_restricts_permissions(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("AIBM_HOST_PORT=18083\nAIBM_GITHUB_PAT=\n", encoding="utf-8")

    update_env_file(env_file, "octocat", "ghp_example_token_value")

    contents = env_file.read_text(encoding="utf-8")
    assert "AIBM_HOST_PORT=18083" in contents
    assert "AIBM_GITHUB_USERNAME=octocat" in contents
    assert "AIBM_GITHUB_PAT=ghp_example_token_value" in contents
    assert env_file.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("username", "pat"),
    [
        ("not a username", "secret"),
        ("octocat", "line1\nline2"),
        ("octocat", ""),
    ],
)
def test_update_env_file_rejects_invalid_credentials(
    tmp_path: Path,
    username: str,
    pat: str,
) -> None:
    with pytest.raises(ValueError):
        update_env_file(tmp_path / ".env", username, pat)


def test_update_env_file_refuses_symlink(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.write_text("KEEP=value\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.symlink_to(actual)

    with pytest.raises(ValueError, match="symbolic link"):
        update_env_file(env_file, "octocat", "secret")

    assert actual.read_text(encoding="utf-8") == "KEEP=value\n"
