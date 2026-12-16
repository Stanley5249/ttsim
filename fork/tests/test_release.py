"""Release decisions and interrupted publishing, tested without writing to GitHub."""

import argparse
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

import release as ci

TAG = "v1.17.1-conda.1"


def release(tag: str, *, draft: bool = False, prerelease: bool = False) -> ci.Release:
    """Return a release record with no assets."""
    return {
        "id": 1,
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "assets": [],
    }


@pytest.mark.parametrize("draft", [False, True])
def test_draft_is_not_published(
    monkeypatch: pytest.MonkeyPatch, *, draft: bool
) -> None:
    """Only a public release counts as published."""
    monkeypatch.setattr(
        ci,
        "run",
        Mock(return_value=Mock(returncode=0, stdout=json.dumps({"draft": draft}))),
    )
    assert ci.is_published("owner/repo", TAG) is not draft


def test_api_failure_is_not_a_missing_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server error must fail instead of reading as a missing release."""
    monkeypatch.setattr(
        ci, "run", Mock(return_value=Mock(returncode=1, stderr="HTTP 503"))
    )
    with pytest.raises(SystemExit):
        ci.is_published("owner/repo", TAG)


def test_highest_version_ignores_draft_and_prerelease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Versions compare numerically, and drafts and prereleases are skipped."""
    releases = [
        release("v1.9.0"),
        release("v1.10.0"),
        release("v2.0.0", draft=True),
        release("v3.0.0", prerelease=True),
    ]
    monkeypatch.setattr(ci, "list_releases", Mock(return_value=releases))
    assert ci.select_tag("") == "v1.10.0"


@pytest.mark.parametrize(
    ("tag", "patch"),
    [
        ("v1.16.0", "v1.16.0/unit-tick.patch"),
        ("v1.17.1", "v1.17.1/unit-tick.patch"),
        ("v1.18.0", "v1.18.0/unit-tick.patch"),
        ("v1.19.0", "v1.18.0/unit-tick.patch"),
        ("v1.20.1", "v1.18.0/unit-tick.patch"),
        ("v1.100.0", "v1.18.0/unit-tick.patch"),
        ("v1.19.0-rc1", None),
        ("v2.0.0", None),
        ("v1.15.1", None),
        ("v1.17.0", None),
    ],
)
def test_patch_for_tag(tag: str, patch: str | None) -> None:
    """Supported tags have a patch and unsupported tags fail."""
    if patch is None:
        with pytest.raises(SystemExit):
            ci.patch_for_tag(tag)
    else:
        assert ci.patch_for_tag(tag) == ci.PATCH_DIR / patch


def test_new_patch_preserves_backfills(monkeypatch: pytest.MonkeyPatch) -> None:
    """A port only changes releases at or after its first tag."""
    monkeypatch.setattr(ci, "PATCH_BASES", ("v1.18.0", "v1.20.1"))
    assert ci.patch_for_tag("v1.20.0") == ci.PATCH_DIR / "v1.18.0/unit-tick.patch"
    assert ci.patch_for_tag("v1.20.1") == ci.PATCH_DIR / "v1.20.1/unit-tick.patch"
    assert ci.patch_for_tag("v1.21.0") == ci.PATCH_DIR / "v1.20.1/unit-tick.patch"


def test_three_way_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept changed context but stop if upstream already made one edit."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ci, "UPSTREAM_URL", str(tmp_path))
    patch = tmp_path / "test.patch"
    monkeypatch.setattr(ci, "patch_for_tag", Mock(return_value=patch))
    ci.git("init")
    ci.git("config", "user.name", "Test")
    ci.git("config", "user.email", "test@example.org")
    source = tmp_path / "source"
    other = tmp_path / "other"
    source.write_text("context\nkeep\nold\n")
    other.write_text("before\n")
    ci.git("add", "source", "other")
    ci.git("commit", "-m", "base")
    source.write_text("context\nkeep\nnew\n")
    other.write_text("after\n")
    ci.git("commit", "-am", "patch")
    patch.write_text(ci.git("format-patch", "--no-signature", "--stdout", "-1") + "\n")
    ci.git("checkout", "--detach", "HEAD^")
    source.write_text("changed\nkeep\nold\n")
    ci.git("commit", "-am", "change context")
    ci.make_candidate("v1.19.0", ci.git("rev-parse", "HEAD"))
    assert Path("candidate/source").read_text() == "changed\nkeep\nnew\n"
    ci.git("worktree", "remove", "candidate")
    other.write_text("after\n")
    ci.git("commit", "-am", "adopt one edit")
    with pytest.raises(SystemExit):
        ci.make_candidate("v1.19.0", ci.git("rev-parse", "HEAD"))


def test_moved_upstream_tag_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fork tag whose base differs from the current upstream tag stops the plan."""

    def git(*args: str) -> str:
        if args[0] == "tag":
            return TAG
        if args[1].endswith("^{tree}"):
            return "tree"
        return "original-upstream"

    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setattr(ci, "select_tag", Mock(return_value="v1.17.1"))
    monkeypatch.setattr(ci, "resolve_upstream", Mock(return_value="moved-upstream"))
    monkeypatch.setattr(ci, "make_candidate", Mock(return_value="candidate"))
    monkeypatch.setattr(ci, "run", Mock())
    monkeypatch.setattr(ci, "git", git)
    with pytest.raises(SystemExit):
        ci.plan(argparse.Namespace(tag=""))


@pytest.mark.parametrize(
    ("published", "tree", "commit", "expected"),
    [
        pytest.param(
            True,
            "tree",
            "candidate",
            "",
            id="published-release-of-this-tree-needs-none",
        ),
        pytest.param(
            False,
            "tree",
            "candidate",
            "v1.15.1-conda.1",
            id="tagged-unpublished-candidate-resumes",
        ),
        pytest.param(
            True,
            "old-tree",
            "old",
            "v1.15.1-conda.2",
            id="changed-tree-takes-the-next-suffix",
        ),
    ],
)
def test_plan_matches_tags_by_tree(  # noqa: PLR0913  # pytest parameters
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    published: bool,
    tree: str,
    commit: str,
    expected: str,
) -> None:
    """A fork tag whose tree equals the candidate's is that release.

    Another tree takes the next suffix.
    """

    def git(*args: str) -> str:
        if args[0] == "tag":
            return "v1.15.1-conda.1"
        ref = args[1]
        if ref == "candidate^{tree}":
            return "tree"
        return {
            "v1.15.1-conda.1^": "upstream",
            "v1.15.1-conda.1^{tree}": tree,
            "v1.15.1-conda.1^{commit}": commit,
        }[ref]

    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setattr(ci, "select_tag", Mock(return_value="v1.15.1"))
    monkeypatch.setattr(ci, "resolve_upstream", Mock(return_value="upstream"))
    monkeypatch.setattr(ci, "make_candidate", Mock(return_value="candidate"))
    monkeypatch.setattr(ci, "run", Mock())
    monkeypatch.setattr(ci, "git", git)
    monkeypatch.setattr(ci, "is_published", Mock(return_value=published))
    ci.plan(argparse.Namespace(tag=""))
    assert f"release_tag={expected}\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("draft", "valid_assets", "newer_release"),
    [
        pytest.param(
            True, True, True, id="resume-draft-without-taking-latest-from-newer-version"
        ),
        pytest.param(True, False, False, id="bad-upload-never-publishes"),
        pytest.param(
            False,
            False,
            False,
            id="public-release-with-changed-assets-fails-without-overwrite",
        ),
    ],
)
def test_publish(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    draft: bool,
    valid_assets: bool,
    newer_release: bool,
) -> None:
    """Publishing resumes drafts, verifies uploads, and leaves public releases alone."""
    for name in ci.REQUIRED_LIBS:
        (tmp_path / name).write_bytes(b"library")
    (tmp_path / "ttsim-1.17.0+conda.1-0.conda").write_bytes(b"package")
    (tmp_path / ci.LEGACY_SUMS).write_text("stale")
    record = release(TAG, draft=draft)
    releases = [record]
    if newer_release:
        releases.append(release("v2.0.0-conda.1"))

    def api(_path: str, *args: str) -> ci.Release:
        if args:
            return record
        record["assets"] = [
            {
                "name": p.name,
                "size": p.stat().st_size,
                "digest": f"sha256:{ci.sha256(p)}",
            }
            for p in tmp_path.iterdir()
            if p.name != ci.LEGACY_SUMS
        ]
        if not valid_assets:
            record["assets"][0]["digest"] = "sha256:wrong"
        return record

    # For a public release, list_releases supplies its assets directly
    api("metadata")
    record["assets"].append({"name": ci.LEGACY_SUMS, "size": 5, "digest": None})
    for key, value in {
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_ACTIONS": "true",
        "GITHUB_RUN_ID": "1",
    }.items():
        monkeypatch.setenv(key, value)
    run, call = Mock(), Mock(side_effect=api)
    monkeypatch.setattr(ci, "candidate", Mock())
    monkeypatch.setattr(ci, "run", run)
    monkeypatch.setattr(ci, "git", Mock(return_value="patch"))
    monkeypatch.setattr(ci, "list_releases", Mock(return_value=releases))
    monkeypatch.setattr(ci, "gh_api", call)
    args = argparse.Namespace(
        dist=str(tmp_path),
        upstream_tag="v1.17.1",
        upstream_sha="upstream",
        candidate="candidate",
        release_tag=TAG,
    )

    if valid_assets:
        ci.publish(args)
    else:
        with pytest.raises(SystemExit):
            ci.publish(args)

    publish_calls = [c for c in call.call_args_list if "draft=false" in c.args]
    if draft and valid_assets:
        assert len(publish_calls) == 1
        assert f"make_latest={str(not newer_release).lower()}" in publish_calls[0].args
        upload = next(
            c.args
            for c in run.call_args_list
            if c.args[:3] == ("gh", "release", "upload")
        )
        assert str(tmp_path / ci.LEGACY_SUMS) not in upload
        assert any(
            c.args[:5] == ("gh", "release", "delete-asset", TAG, ci.LEGACY_SUMS)
            for c in run.call_args_list
        )
        notes = next(
            arg
            for c in call.call_args_list
            for arg in c.args
            if arg.startswith("body=")
        )
        assert "/actions/runs/1" in notes
        assert "/fork/patches/v1.17.1/unit-tick.patch" in notes
        assert "tenstorrent/ttsim@upstrea" in notes
    else:
        assert publish_calls == []


def test_local_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local notes keep provenance without linking a GitHub Actions run."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("GITHUB_SERVER_URL", raising=False)
    args = argparse.Namespace(
        upstream_tag="v1.17.1",
        upstream_sha="upstream",
        candidate="candidate",
        release_tag=TAG,
    )
    notes = ci.release_notes(args, "owner/repo", "123456789")
    assert notes.startswith("Built locally")
    assert "/blob/123456789/fork/patches/v1.17.1/unit-tick.patch" in notes
    assert "/actions/runs/" not in notes


def test_release_needs_its_conda_package(tmp_path: Path) -> None:
    """A release whose conda package is missing stops before anything is uploaded."""
    for name in ci.REQUIRED_LIBS:
        (tmp_path / name).write_bytes(b"library")
    with pytest.raises(SystemExit):
        ci.release_files(tmp_path)
    (tmp_path / "ttsim-1.0.0+conda.1-0.conda").write_bytes(b"package")
    files = ci.release_files(tmp_path)
    assert tmp_path / "ttsim-1.0.0+conda.1-0.conda" in files
    # An extra package, even an empty one, is not this release's.
    (tmp_path / "ttsim-1.0.0+conda.1-1.conda").write_bytes(b"")
    with pytest.raises(SystemExit):
        ci.release_files(tmp_path)
