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


def test_version_bump_pushes_with_the_app_token(tmp_path: Path):
    job = load(render(tmp_path) / "bump-version.yaml")["jobs"]["bump-version"]
    uses = [step.get("uses", "").split("@")[0] for step in job["steps"]]
    token = job["steps"][uses.index("actions/create-github-app-token")]
    checkout = job["steps"][uses.index("actions/checkout")]

    assert uses.index("actions/create-github-app-token") < uses.index("actions/checkout")
    assert token["with"]["app-id"] == "${{ secrets.RELEASE_APP_ID }}"
    assert token["with"]["private-key"] == "${{ secrets.RELEASE_APP_PRIVATE_KEY }}"
    # git push uses the credentials that checkout saves, for commits and tags alike.
    assert checkout["with"]["token"] == f"${{{{ steps.{token['id']}.outputs.token }}}}"
    assert checkout["with"].get("persist-credentials", "true") == "true"
    # The default token must not be able to push.
    assert job["permissions"] == {"contents": "read"}


def test_version_bump_skips_pushes_by_bots(tmp_path: Path):
    # The App pushes the bump, and unlike GITHUB_TOKEN its pushes start workflows.
    job = load(render(tmp_path) / "bump-version.yaml")["jobs"]["bump-version"]
    assert job["if"] == "github.event.sender.type != 'Bot'"


def test_release_starts_the_build_as_its_own_run_of_the_new_tag(tmp_path: Path):
    workflows = render(tmp_path)
    job = load(workflows / "bump-version.yaml")["jobs"]["start-build"]
    [step] = job["steps"]
    assert job["permissions"] == {"actions": "write"}
    assert step["env"]["TAG"] == "${{ needs.bump-version.outputs.tag_name }}"
    # `gh` replaced by `echo` shows the command that would run.
    result = subprocess.run(
        ["bash", "-e", "-c", "gh() { echo \"$@\"; }\n" + step["run"]],
        env={"TAG": "1.2.3"},
        capture_output=True,
        text=True,
    )
    assert result.stdout.split() == ["workflow", "run", "build-python.yaml", "--ref", "1.2.3", "-f", "ref=1.2.3"]
    # PyPI rejects attestations made in a called workflow, so it must not be callable.
    assert set(load(workflows / "build-python.yaml")["on"]) == {"workflow_dispatch"}


@pytest.mark.parametrize(
    ["workflow", "job"],
    [
        ("build-python.yaml", "build-package"),
        ("release-github.yaml", "release-github"),
        ("release-container.yaml", "build-and-push-image"),
    ],
)
def test_release_jobs_check_out_the_requested_ref(tmp_path: Path, workflow: str, job: str):
    steps = load(render(tmp_path) / workflow)["jobs"][job]["steps"]
    [checkout] = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"]["ref"] == "${{ inputs.ref }}"


def test_docs_preview_publishes_only_to_the_preview_location(tmp_path: Path):
    job = load(render(tmp_path) / "publish-docs-preview.yaml")["jobs"]["publish-preview-docs"]
    commands = [step["run"] for step in job["steps"] if "run" in step]
    assert commands == ["uv sync --group docs", "uv run mkdocs build --strict"]
    # Without another umbrella-dir, this action writes only to pr-preview/pr-<number>.
    assert job["steps"][-1]["uses"].startswith("rossjrw/pr-preview-action@")
    assert job["steps"][-1]["with"] == {"source-dir": "./site/"}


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
