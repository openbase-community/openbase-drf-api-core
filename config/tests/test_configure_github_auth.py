import json
import subprocess
from pathlib import Path

import pytest

from scripts.configure_github_auth import main

DOCKERFILE = Path(__file__).parents[2] / "Dockerfile"
INSTALL_SCRIPT = Path(__file__).parents[2] / "scripts" / "install_app_requirements.sh"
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
    # The base sync configures and cleans up GitHub auth inline...
    sync_layer = install_layers[0]
    assert sync_layer.index("configure_github_auth.py configure") < sync_layer.index(
        "uv "
    )
    assert sync_layer.index("uv ") < sync_layer.index(
        "configure_github_auth.py cleanup"
    )
    # ...and every app-requirement slot goes through the one install script,
    # which removes the auth again on exit, including after a failed install.
    for install_layer in install_layers[1:]:
        assert (
            "sh /app/scripts/install_app_requirements.sh /tmp/app-requirements.txt"
            in (install_layer)
        )
    script = INSTALL_SCRIPT.read_text(encoding="utf-8")
    assert script.index("configure_github_auth.py configure") < script.index(
        "trap cleanup_github_auth EXIT"
    )
    assert script.index("trap ") < script.index("uv pip install")


def test_install_script_passes_each_requirement_line_whole(tmp_path):
    # PEP 508 direct references contain spaces; xargs used to split them.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    for tool in ("python", "uv"):
        stub = bin_dir / tool
        stub.write_text(
            f'#!/bin/sh\nfor arg in "$@"; do printf "%s|" "$arg"; done >> {calls}\necho >> {calls}\n',
            encoding="utf-8",
        )
        stub.chmod(0o755)
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "mypkg @ git+https://github.com/o/r.git@abc\n\nother==1.0",  # no trailing newline
        encoding="utf-8",
    )

    subprocess.run(  # noqa: S603 - runs the repo's own install script with test inputs
        ["/bin/sh", str(INSTALL_SCRIPT), str(requirements)],
        check=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
    )

    lines = calls.read_text(encoding="utf-8").splitlines()
    assert lines == [
        "/app/scripts/configure_github_auth.py|configure|",
        "pip|install|--python|/app/.venv/bin/python|mypkg @ git+https://github.com/o/r.git@abc|",
        "pip|install|--python|/app/.venv/bin/python|other==1.0|",
        "/app/scripts/configure_github_auth.py|cleanup|",
    ]


def test_install_script_skips_an_empty_slot_without_touching_auth(tmp_path):
    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")

    result = subprocess.run(  # noqa: S603 - runs the repo's own install script with test inputs
        ["/bin/sh", str(INSTALL_SCRIPT), str(empty)],
        check=False,
        env={"PATH": "/nonexistent"},
    )

    assert result.returncode == 0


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


def _stub_tools(tmp_path, *, python_body: str, uv_body: str) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    for tool, body in (("python", python_body), ("uv", uv_body)):
        stub = bin_dir / tool
        stub.write_text(
            f'#!/bin/sh\necho "{tool} $*" >> {calls}\n{body}\n', encoding="utf-8"
        )
        stub.chmod(0o755)
    return bin_dir, calls


def test_install_script_fails_the_build_when_cleanup_fails(tmp_path):
    # A layer committed after a failed cleanup would keep the tokens.
    bin_dir, _calls = _stub_tools(
        tmp_path,
        python_body='case "$*" in *cleanup) exit 3;; esac',
        uv_body="exit 0",
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("pkg==1.0\n", encoding="utf-8")

    result = subprocess.run(  # noqa: S603 - runs the repo's own install script with test inputs
        ["/bin/sh", str(INSTALL_SCRIPT), str(requirements)],
        check=False,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
    )

    assert result.returncode != 0


def test_install_script_cleans_up_and_fails_when_an_install_fails(tmp_path):
    bin_dir, calls = _stub_tools(tmp_path, python_body="exit 0", uv_body="exit 7")
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("first==1.0\nsecond==1.0\n", encoding="utf-8")

    result = subprocess.run(  # noqa: S603 - runs the repo's own install script with test inputs
        ["/bin/sh", str(INSTALL_SCRIPT), str(requirements)],
        check=False,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
    )

    assert result.returncode != 0
    lines = calls.read_text(encoding="utf-8").splitlines()
    assert lines[0].endswith("configure")
    assert "first==1.0" in lines[1]
    # The second requirement is never attempted, and auth is removed once.
    assert [line for line in lines if "second==1.0" in line] == []
    assert [line for line in lines if line.endswith("cleanup")] == [lines[-1]]


def test_install_script_keeps_installs_from_reading_the_requirements_file(tmp_path):
    # An install that reads stdin must not swallow the remaining requirements.
    bin_dir, calls = _stub_tools(
        tmp_path, python_body="exit 0", uv_body="cat > /dev/null"
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("first==1.0\nsecond==1.0\n", encoding="utf-8")

    subprocess.run(  # noqa: S603 - runs the repo's own install script with test inputs
        ["/bin/sh", str(INSTALL_SCRIPT), str(requirements)],
        check=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
    )

    installs = [
        line for line in calls.read_text(encoding="utf-8").splitlines() if "uv " in line
    ]
    assert len(installs) == 2
