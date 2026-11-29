"""Unit tests for the ``image-kit build`` local workflow and CLI metadata."""

from __future__ import annotations

import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from image_kit import cli
from image_kit.repository import RepositoryError

REVISION = "a" * 40


def _make_sample_repo(tmp_path: Path) -> Path:
    """Create a minimal two-image v2 repository under ``tmp_path``.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Temporary directory root.

    Returns
    -------
    pathlib.Path
        Path to the initialized consumer repository.
    """
    (tmp_path / "pyproject.toml").write_text(
        '[tool.image-kit]\nregistry = "ghcr.io"\nsource-repository = "DKUAV/images"\n',
        encoding="utf-8",
    )
    (tmp_path / "src/_tests").mkdir(parents=True)
    (tmp_path / "src/_tests/_lib.sh").write_text("true\n", encoding="utf-8")
    (tmp_path / "src/_tests/smoke.sh").write_text("true\n", encoding="utf-8")

    for name, platforms, base in (
        (
            "demo-base",
            ["linux/amd64", "linux/arm64"],
            {"image": "ubuntu:24.04", "digest": None},
        ),
        (
            "demo-dev",
            ["linux/amd64"],
            {"target": "demo-base/v1", "context": "internal_base"},
        ),
    ):
        directory = tmp_path / "src" / name
        directory.mkdir(parents=True)
        (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        manifest = {
            "schema_version": 2,
            "name": name,
            "description": f"{name} image",
            "dockerfile": f"src/{name}/Dockerfile",
            "context": ".",
            "platforms": platforms,
            "inputs": [f"src/{name}/Dockerfile"],
            "publish": True,
            "variants": [
                {
                    "id": "v1",
                    "base": base,
                    "build_args": {},
                    "tests": [
                        {
                            "library": "src/_tests/_lib.sh",
                            "script": "src/_tests/smoke.sh",
                            "inputs": ["src/_tests/_lib.sh"],
                            "policy": "required",
                            "entrypoint": "bash",
                        }
                    ],
                }
            ],
        }
        (directory / "image.yml").write_text(
            yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8"
        )
    return tmp_path


def test_single_cli_entrypoint_in_pyproject() -> None:
    """Keep only ``image-kit`` in ``[project.scripts]``."""
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts == {"image-kit": "image_kit.cli:main"}


@pytest.mark.parametrize(
    "machine,expected",
    [
        ("x86_64", "linux/amd64"),
        ("AMD64", "linux/amd64"),
        ("aarch64", "linux/arm64"),
        ("arm64", "linux/arm64"),
    ],
)
def test_detect_platform(machine: str, expected: str) -> None:
    """Map supported host CPU architectures to OCI platforms.

    Parameters
    ----------
    machine : str
        Simulated ``platform.machine()`` value.
    expected : str
        Expected OCI platform string.
    """
    assert cli._detect_platform(machine) == expected


def test_detect_platform_rejects_unknown() -> None:
    """Reject unsupported CPU architectures."""
    with pytest.raises(RepositoryError, match="unsupported host architecture"):
        cli._detect_platform("riscv64")


def test_build_dry_run_infers_owner_and_expands_ancestors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Expand parent dependencies and infer owner in ``build --dry-run``.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Temporary directory root.
    capsys : pytest.CaptureFixture[str]
        Captured stdout/stderr fixture.
    """
    repo_root = _make_sample_repo(tmp_path)
    assert (
        cli.run(
            [
                "--root",
                str(repo_root),
                "build",
                "demo-dev",
                "--platform",
                "linux/amd64",
                "--revision",
                REVISION,
                "--dry-run",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "Dry run (build-test): platform=linux/amd64 owner=dkuav" in output
    assert "demo-base/v1, demo-dev/v1" in output


def test_build_rejects_invalid_selection_and_platform_mismatch(
    tmp_path: Path,
) -> None:
    """Reject missing targets, conflicting flags, and unsupported platforms.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Temporary directory root.
    """
    repo_root = _make_sample_repo(tmp_path)
    with pytest.raises(RepositoryError, match="provide an image name"):
        cli.run(["--root", str(repo_root), "build", "--revision", REVISION])
    with pytest.raises(RepositoryError, match="not both"):
        cli.run(
            [
                "--root",
                str(repo_root),
                "build",
                "demo-dev",
                "--all",
                "--revision",
                REVISION,
            ]
        )
    with pytest.raises(
        RepositoryError, match="no selected targets support platform linux/arm64"
    ):
        cli.run(
            [
                "--root",
                str(repo_root),
                "build",
                "demo-dev",
                "--platform",
                "linux/arm64",
                "--revision",
                REVISION,
                "--dry-run",
            ]
        )


def test_build_dispatches_build_test_and_no_test(tmp_path: Path) -> None:
    """Run ``_build_test`` by default and ``docker buildx bake`` for ``--no-test``.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Temporary directory root.
    """
    repo_root = _make_sample_repo(tmp_path)
    with patch.object(cli, "_build_test") as mock_build_test:
        assert (
            cli.run(
                [
                    "--root",
                    str(repo_root),
                    "build",
                    "demo-dev/v1",
                    "--platform",
                    "linux/amd64",
                    "--revision",
                    REVISION,
                ]
            )
            == 0
        )
    mock_build_test.assert_called_once()
    _, build_args, plan = mock_build_test.call_args.args
    assert build_args.owner == "dkuav"
    assert build_args.platform == "linux/amd64"
    assert [item["name"] for item in plan["targets"]] == ["demo-base", "demo-dev"]

    with patch.object(cli.subprocess, "run") as mock_subproc:
        assert (
            cli.run(
                [
                    "--root",
                    str(repo_root),
                    "build",
                    "--all",
                    "--platform",
                    "linux/amd64",
                    "--revision",
                    REVISION,
                    "--no-test",
                ]
            )
            == 0
        )
    mock_subproc.assert_called_once()
    assert mock_subproc.call_args.args[0][:4] == [
        "docker",
        "buildx",
        "bake",
        "--file",
    ]


def test_auto_derives_dockerfile_copy_and_test_library_inputs(tmp_path: Path) -> None:
    """Derive ``COPY`` sources and ``tests[].library`` without redundant YAML lists.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Temporary directory root.
    """
    from image_kit.repository import ImageRepository

    (tmp_path / "pyproject.toml").write_text(
        '[tool.image-kit]\nregistry = "ghcr.io"\nsource-repository = "DKUAV/images"\n',
        encoding="utf-8",
    )
    (tmp_path / "src/_scripts").mkdir(parents=True)
    (tmp_path / "src/_scripts/setup.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (tmp_path / "src/_tests").mkdir(parents=True)
    (tmp_path / "src/_tests/_lib.sh").write_text("true\n", encoding="utf-8")
    (tmp_path / "src/_tests/smoke.sh").write_text("true\n", encoding="utf-8")
    image_dir = tmp_path / "src/demo"
    image_dir.mkdir(parents=True)
    (image_dir / "Dockerfile").write_text(
        "FROM scratch AS stage\n"
        "COPY --chmod=0755 src/_scripts/setup.sh \\\n"
        "    /tmp/setup.sh\n"
        "FROM scratch\n"
        "COPY --from=stage /tmp/setup.sh /tmp/setup.sh\n",
        encoding="utf-8",
    )
    manifest = {
        "schema_version": 2,
        "name": "demo",
        "description": "Demo image",
        "dockerfile": "src/demo/Dockerfile",
        "context": ".",
        "platforms": ["linux/amd64"],
        "publish": True,
        "variants": [
            {
                "id": "v1",
                "base": {"image": "ubuntu:24.04", "digest": None},
                "build_args": {},
                "tests": [
                    {
                        "library": "src/_tests/_lib.sh",
                        "script": "src/_tests/smoke.sh",
                        "policy": "required",
                        "entrypoint": "bash",
                    }
                ],
            }
        ],
    }
    (image_dir / "image.yml").write_text(
        yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8"
    )

    repo = ImageRepository(tmp_path).load()
    assert repo.families["demo"].inputs == ("src/_scripts/setup.sh",)
    assert repo.variants[("demo", "v1")].tests[0].inputs == ("src/_tests/_lib.sh",)
    assert repo.affected(["src/_scripts/setup.sh"]) == {("demo", "v1")}
    assert repo.affected(["src/_tests/_lib.sh"]) == {("demo", "v1")}
    assert (tmp_path / "src/_scripts/setup.sh") in repo.shell_files()
    assert (tmp_path / "src/_tests/_lib.sh") in repo.shell_files()
