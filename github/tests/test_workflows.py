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
    workflows = render(tmp_path, default_branch=branch, container="yes" if branch == "main" else "")
    assert load(workflows / "bump-version.yaml")["on"] == {"push": {"branches": [branch]}}

    files = sorted(str(path) for path in workflows.iterdir())
    # ponytail: actionlint 1.7.12 does not know `queue` yet. Remove the exception when it does.
    ignore = ["-ignore", 'unexpected key "queue" for "concurrency" section']
    result = subprocess.run(["actionlint", "-no-color", *ignore, *files], capture_output=True, text=True)

    assert result.returncode == 0, result.stdout + result.stderr


def test_tests_run_on_every_pull_request(tmp_path: Path):
    workflow = load(render(tmp_path) / "test.yaml")
    assert workflow["on"] == {"pull_request": ""}


def test_tests_get_a_read_only_token(tmp_path: Path):
    """The organization's default token can write."""
    assert load(render(tmp_path) / "test.yaml")["permissions"] == {"contents": "read"}


@pytest.mark.parametrize(
    ["answers", "expected"],
    [
        pytest.param({}, ["3.12", "3.13", "3.14"], id="default"),
        pytest.param({"python_versions": "3.10,3.14"}, ["3.10", "3.14"], id="several"),
        pytest.param({"python_versions": "3.14"}, ["3.14"], id="one"),
    ],
)
def test_python_versions_come_from_the_answer(tmp_path: Path, answers: dict, expected: list):
    source = (render(tmp_path, **answers) / "test.yaml").read_text()
    # Use the default loader: an unquoted 3.10 would be read as 3.1.
    workflow = yaml.safe_load(source)
    assert workflow["jobs"]["test"]["strategy"]["matrix"]["python-version"] == expected


@pytest.mark.parametrize(
    ["matrix_result", "passes"],
    [("success", True), ("failure", False), ("cancelled", False), ("skipped", False)],
)
def test_aggregate_job_passes_only_when_the_matrix_does(tmp_path: Path, matrix_result: str, passes: bool):
    jobs = load(render(tmp_path) / "test.yaml")["jobs"]
    [job] = [job for job in jobs.values() if job.get("name") == "Tests passed"]
    assert job["needs"] == "test"
    assert job["if"] == "always()"  # Without this, a failed matrix skips the job, and a skipped check counts as passed.

    [step] = job["steps"]
    script = step["run"].replace("${{ needs.test.result }}", matrix_result)
    assert (subprocess.run(["bash", "-e", "-c", script]).returncode == 0) is passes


SHARED = "callowayproject/.github/.github/workflows"


@pytest.mark.parametrize(
    ["workflow", "job", "shared", "permissions"],
    [
        ("bump-version.yaml", "bump-version", "bump-version", {"actions": "write", "contents": "read"}),
        (
            "bump-version-preview.yaml",
            "preview-version",
            "bump-version-preview",
            {"contents": "read", "pull-requests": "write"},
        ),
        (
            "codeql-analysis.yml",
            "analyze",
            "codeql",
            {"actions": "read", "contents": "read", "security-events": "write"},
        ),
        ("build-python.yaml", "release-github", "release-github", {"contents": "write"}),
        (
            "build-python.yaml",
            "release-container",
            "release-container",
            {"contents": "read", "packages": "write", "attestations": "write", "id-token": "write"},
        ),
    ],
)
def test_release_steps_call_the_shared_workflows(tmp_path: Path, workflow: str, job: str, shared: str, permissions: dict):
    called = load(render(tmp_path, container="yes") / workflow)["jobs"][job]
    assert called["uses"] == f"{SHARED}/{shared}.yaml@main"
    # The shared workflow asks for these. If the caller grants less, GitHub refuses to start it.
    assert called["permissions"] == permissions


def test_version_bump_passes_the_app_secrets(tmp_path: Path):
    secrets = load(render(tmp_path) / "bump-version.yaml")["jobs"]["bump-version"]["secrets"]
    assert secrets == {name: f"${{{{ secrets.{name} }}}}" for name in ("RELEASE_APP_ID", "RELEASE_APP_PRIVATE_KEY")}


@pytest.mark.parametrize("container", ["", "yes"])
def test_only_a_repo_with_a_container_publishes_one(tmp_path: Path, container: str):
    jobs = load(render(tmp_path, container=container) / "build-python.yaml")["jobs"]
    assert ("release-container" in jobs) is bool(container)


def test_the_package_is_built_and_published_by_the_repos_own_workflow(tmp_path: Path):
    workflow = load(render(tmp_path) / "build-python.yaml")
    # PyPI rejects trusted publishing and attestations from a called workflow, so it must not be callable.
    assert set(workflow["on"]) == {"workflow_dispatch"}
    [checkout] = [s for s in workflow["jobs"]["build-package"]["steps"] if s.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"]["ref"] == "${{ inputs.ref }}"
    publish = workflow["jobs"]["release-pypi"]
    assert publish["permissions"] == {"contents": "read", "id-token": "write"}
    assert publish["steps"][-1]["uses"].startswith("pypa/gh-action-pypi-publish@")


def test_docs_preview_publishes_only_to_the_preview_location(tmp_path: Path):
    job = load(render(tmp_path) / "publish-docs-preview.yaml")["jobs"]["publish-preview-docs"]
    commands = [step["run"] for step in job["steps"] if "run" in step]
    assert commands == ["uv sync --group docs", "uv run mkdocs build --strict"]
    # Without another umbrella-dir, this action writes only to pr-preview/pr-<number>.
    assert job["steps"][-1]["uses"].startswith("rossjrw/pr-preview-action@")
    assert job["steps"][-1]["with"] == {"source-dir": "./site/"}


def test_vitepress_docs_use_the_shared_workflow(tmp_path: Path):
    workflow = load(render(tmp_path, vitepress_directory="docs") / "docs.yaml")
    assert workflow["on"]["push"] == {"branches": ["main"]}
    assert "closed" in workflow["on"]["pull_request"]["types"]  # That removes the preview.
    [job] = workflow["jobs"].values()
    assert job["uses"] == f"{SHARED}/docs-vitepress.yaml@main"
    assert job["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert job["with"] == {"directory": "docs"}


def test_live_docs_keep_the_previews(tmp_path: Path):
    job = load(render(tmp_path) / "publish-docs.yaml")["jobs"]["publish-docs"]
    assert "gh-deploy" not in str(job)  # It replaces the whole branch, previews included.
    deploy = job["steps"][-1]
    assert deploy["uses"].startswith("JamesIves/github-pages-deploy-action@")
    assert deploy["with"]["clean-exclude"] == "pr-preview/"
    assert deploy["with"]["force"] == "false"  # The default is a force push.


def test_docs_publishing_takes_turns(tmp_path: Path):
    workflows = render(tmp_path)
    for name in ("publish-docs.yaml", "publish-docs-preview.yaml"):
        [job] = load(workflows / name)["jobs"].values()
        # Without `queue: max`, GitHub cancels all but the newest waiting job.
        assert job["concurrency"] == {"group": "gh-pages", "queue": "max"}


def test_pull_requests_are_reviewed_by_the_shared_workflow(tmp_path: Path):
    workflow = load(render(tmp_path) / "pr-review.yaml")
    assert workflow["on"] == {
        "pull_request": "",  # Opened, reopened and pushed to.
        "pull_request_target": {"types": ["labeled"]},  # For forks.
    }

    [job] = workflow["jobs"].values()
    assert job["uses"] == "callowayproject/.github/.github/workflows/pr-review.yaml@main"
    # The shared workflow asks for these. If the caller grants less, GitHub refuses to start it.
    assert job["permissions"] == {"contents": "read", "issues": "read", "pull-requests": "write"}
    assert job["secrets"] == {"OPENROUTER_API_KEY": "${{ secrets.OPENROUTER_API_KEY }}"}
