"""
Checks of the workflows rendered from the github pattern.

Run with: uv run --with project-forge --with actionlint-py pytest github/tests
"""

import subprocess
from pathlib import Path

import pytest
import yaml
from project_forge.testing import Forger

PATTERN_PATH = Path(__file__).parent.parent / "pattern.toml"


def render(output_dir: Path, **answers: str) -> Path:
    """Render the pattern and return the path to its workflows."""
    context = {"project_name": "My Project", "default_branch": "main", **answers}
    result = Forger(output_dir).forge(PATTERN_PATH, initial_context=context)
    assert result.exception is None
    return result.project_dir / ".github" / "workflows"


def load(path: Path) -> dict:
    """Load a workflow. BaseLoader keeps every scalar a string, so `on` is not read as a boolean."""
    return yaml.load(path.read_text(), Loader=yaml.BaseLoader)


@pytest.mark.parametrize("branch", ["main", "master"])
def test_workflows_pass_actionlint(tmp_path: Path, branch: str):
    workflows = render(tmp_path, default_branch=branch)
    assert load(workflows / "bump-version.yaml")["on"]["pull_request"]["branches"] == [branch]

    files = sorted(str(path) for path in workflows.iterdir())
    result = subprocess.run(["actionlint", "-no-color", *files], capture_output=True, text=True)

    assert result.returncode == 0, result.stdout + result.stderr


def test_tests_run_on_every_pull_request(tmp_path: Path):
    workflow = load(render(tmp_path) / "test.yaml")
    assert workflow["on"] == {"pull_request": ""}
