import json
import subprocess
from pathlib import Path

import pytest

from scripts.configure_github_auth import main

DOCKERFILE = Path(__file__).parents[2] / "Dockerfile"
INSTALL_LAYER_START = "RUN --mount=type=secret,id=gh_pat,uid=5678 \\\n"


def _docker_install_layers() -> list[str]:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    return [
        layer.split("\nRUN ", 1)[0]
        for layer in dockerfile.split(INSTALL_LAYER_START)[1:]
    ]


def test_docker_install_layers_mount_configure_and_cleanup_owner_tokens():
    install_layers = _docker_install_layers()

    assert len(install_layers) == 11
    for install_layer in install_layers:
        assert "id=openbase_github_tokens_json" in install_layer
        assert install_layer.index(
            "configure_github_auth.py configure"
        ) < install_layer.index("uv ")
        assert install_layer.index("uv ") < install_layer.index(
            "configure_github_auth.py cleanup"
        )


def test_docker_installs_run_as_the_runtime_user_without_a_recursive_chown():
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    before_installs = dockerfile.split(INSTALL_LAYER_START, 1)[0]

    # The runtime user owns /app from the start, so nothing re-copies the
    # whole of /app into another layer at the end of the build.
    assert "chown -R" not in dockerfile
    assert "COPY --chown=appuser:appuser . /app" in before_installs
    assert before_installs.rstrip().endswith("USER appuser")
    # A secret mounted without the runtime user's UID is unreadable to it.
    for line in dockerfile.splitlines():
        if "--mount=type=secret" in line:
            assert ",uid=5678" in line


def test_docker_install_slots_each_read_only_their_own_requirement_file():
    app_requirement_layers = _docker_install_layers()[1:]

    sources = [
        layer.split("from=app-requirement-slots,source=", 1)[1].split(",", 1)[0]
        for layer in app_requirement_layers
    ]
    assert sources == [f"/slots/{slot}.txt" for slot in range(1, 10)] + [
        "/slots/rest.txt"
    ]
    for layer in app_requirement_layers:
        assert layer.count("--mount=type=bind") == 1


def test_configure_and_cleanup_owner_specific_rewrites(tmp_path, monkeypatch):
    secret_path = tmp_path / "github-tokens.json"
    secret_path.write_text(
        json.dumps(
            {
                "big-help-ai": "big-help-token",
                "montaguegabe": "montague-token",
            }
        ),
        encoding="utf-8",
    )
    global_config = tmp_path / "gitconfig"
    gh_pat_path = tmp_path / "gh-pat"
    gh_pat_path.write_text("legacy-token", encoding="utf-8")
    platform_token_path = tmp_path / "platform-token"
    platform_token_path.write_text("platform-token", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    secret_arguments = [
        "--secret-path",
        str(secret_path),
        "--gh-pat-path",
        str(gh_pat_path),
        "--platform-token-path",
        str(platform_token_path),
    ]

    assert main(["configure", *secret_arguments]) == 0
    configured = subprocess.run(
        ["/usr/bin/git", "config", "--global", "--get-regexp", r"^url\."],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "github.com/big-help-ai/" in configured
    assert "github.com/montaguegabe/" in configured
    assert "github.com/openbase-community/" in configured
    assert " https://github.com/\n" in configured

    assert main(["cleanup", *secret_arguments]) == 0
    result = subprocess.run(
        ["/usr/bin/git", "config", "--global", "--get-regexp", r"^url\."],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert result.stdout == ""


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"owner/child": "super-secret-value"},
        {"owner": ""},
        {"owner": 123},
    ],
)
def test_rejects_invalid_secret_without_echoing_it(tmp_path, payload):
    secret_path = tmp_path / "github-tokens.json"
    secret_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(
        (TypeError, ValueError), match="GitHub owner-token secret"
    ) as raised:
        main(["configure", "--secret-path", str(secret_path)])

    assert "super-secret-value" not in str(raised.value)
