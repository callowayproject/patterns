"""Checks of the workflow that merges safe dependency pull requests."""

from pathlib import Path

from test_workflows import load, render


def test_safe_dependency_updates_are_merged_by_the_shared_workflow(tmp_path: Path):
    workflows = render(tmp_path)
    workflow = load(workflows / "auto-merge.yaml")
    # The shared workflow has a job for the first, and one for the other two.
    assert workflow["on"] == {
        "pull_request": "",  # GitHub blocks pull_request_target in public repositories.
        "status": "",
        "workflow_run": {"workflows": [load(workflows / "test.yaml")["name"]], "types": ["completed"]},
    }

    [job] = workflow["jobs"].values()
    assert job["uses"] == "callowayproject/.github/.github/workflows/auto-merge.yaml@main"
    # The shared workflow asks for these. If the caller grants less, GitHub refuses to start it.
    assert job["permissions"] == {
        "checks": "read",
        "contents": "write",
        "pull-requests": "write",
        "statuses": "read",
    }
    # With another token, the merge would start a release.
    assert "secrets" not in job
