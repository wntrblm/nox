import textwrap
from pathlib import Path

import pytest

import nox


def test_load_pyproject(tmp_path: Path) -> None:
    filepath = tmp_path / "example.toml"
    filepath.write_text(
        """
        [project]
        name = "hi"
        version = "1.0"
        dependencies = ["numpy", "requests"]
        """,
        encoding="utf-8",
    )

    toml = nox.project.load_toml(filepath)
    assert toml["project"]["dependencies"] == ["numpy", "requests"]


@pytest.mark.parametrize("example", ["example.py", "example"])
def test_load_script_block(tmp_path: Path, example: str) -> None:
    filepath = tmp_path / example
    filepath.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/env pipx run
            # /// script
            # requires-python = ">=3.11"
            # dependencies = [
            #   "requests<3",
            #   "rich",
            # ]
            # ///

            import requests
            from rich.pretty import pprint

            resp = requests.get("https://peps.python.org/api/peps.json")
            data = resp.json()
            pprint([(k, v["title"]) for k, v in data.items()][:10])
            """
        ),
        encoding="utf-8",
    )

    toml = nox.project.load_toml(filepath)
    assert toml["dependencies"] == ["requests<3", "rich"]


def test_load_script_block_after_bom(tmp_path: Path) -> None:
    filepath = tmp_path / "example.py"
    filepath.write_text(
        textwrap.dedent(
            """\
            # /// script
            # dependencies = ["rich"]
            # ///
            import rich
            """
        ),
        encoding="utf-8-sig",
    )

    toml = nox.project.load_toml(filepath)
    assert toml["dependencies"] == ["rich"]


def test_load_empty_script_block(tmp_path: Path) -> None:
    filepath = tmp_path / "example.py"
    filepath.write_text("# /// script\n# ///", encoding="utf-8")

    assert nox.project.load_toml(filepath) == {}


def test_load_duplicate_script_blocks_when_one_is_empty(tmp_path: Path) -> None:
    filepath = tmp_path / "example.py"
    filepath.write_text(
        '# /// script\n# ///\n\n# /// script\n# dependencies = ["nox"]\n# ///\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Multiple script blocks found"):
        nox.project.load_toml(filepath)


def test_load_script_block_with_declared_encoding(tmp_path: Path) -> None:
    path = tmp_path / "example.py"
    path.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/env python
            # coding: latin-1
            # /// script
            # dependencies = ["rich"]
            # description = "Café"
            # ///
            """
        ),
        encoding="latin-1",
    )

    assert nox.project.load_toml(path) == {
        "dependencies": ["rich"],
        "description": "Café",
    }


def test_load_no_script_block(tmp_path: Path) -> None:
    filepath = tmp_path / "example.py"
    filepath.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/python

            import requests
            from rich.pretty import pprint

            resp = requests.get("https://peps.python.org/api/peps.json")
            data = resp.json()
            pprint([(k, v["title"]) for k, v in data.items()][:10])
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="No script block found"):
        nox.project.load_toml(filepath)


def test_load_multiple_script_block(tmp_path: Path) -> None:
    filepath = tmp_path / "example.py"
    filepath.write_text(
        textwrap.dedent(
            """\
            # /// script
            # dependencies = [
            #   "requests<3",
            #   "rich",
            # ]
            # ///

            # /// script
            # requires-python = ">=3.11"
            # ///

            import requests
            from rich.pretty import pprint

            resp = requests.get("https://peps.python.org/api/peps.json")
            data = resp.json()
            pprint([(k, v["title"]) for k, v in data.items()][:10])
            """
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Multiple script blocks found"):
        nox.project.load_toml(filepath)


def test_load_non_recognised_extension() -> None:
    msg = "Extension must be .py or .toml, got .txt"
    with pytest.raises(ValueError, match=msg):
        nox.project.load_toml("some.txt")


def test_load_missing_script_missing_ok(tmp_path: Path) -> None:
    filepath = tmp_path / "noxfile.py"
    assert nox.project.load_toml(filepath, missing_ok=True) == {}


def test_load_missing_script_default_raises(tmp_path: Path) -> None:
    filepath = tmp_path / "noxfile.py"
    with pytest.raises(FileNotFoundError):
        nox.project.load_toml(filepath)


def test_load_missing_toml_missing_ok(tmp_path: Path) -> None:
    filepath = tmp_path / "pyproject.toml"
    assert nox.project.load_toml(filepath, missing_ok=True) == {}


@pytest.mark.parametrize("suffix", [".py", ".toml"])
def test_load_unreadable_path_missing_ok(tmp_path: Path, suffix: str) -> None:
    # The path exists but can not be read; ``missing_ok`` covers that too.
    filepath = tmp_path / f"noxfile{suffix}"
    filepath.mkdir()
    assert nox.project.load_toml(filepath, missing_ok=True) == {}


@pytest.mark.parametrize("suffix", [".py", ".toml"])
def test_load_unreadable_path_default_raises(tmp_path: Path, suffix: str) -> None:
    filepath = tmp_path / f"noxfile{suffix}"
    filepath.mkdir()
    with pytest.raises(OSError, match=filepath.name):
        nox.project.load_toml(filepath)
