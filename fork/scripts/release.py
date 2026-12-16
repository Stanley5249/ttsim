#!/usr/bin/env python3
"""Release an upstream tenstorrent/ttsim vX.Y.Z as the fork release vX.Y.Z-conda.N.

A release is the upstream tag commit with its unit-tick patch from fork/patches applied
on top. The patch steps each Tensix tile and eth core once per clock, so the wall clock
never repeats on one core. The -conda.N suffix matches the tt-metal fork. The candidate
commit depends on the upstream commit and the patch (fixed committer, committer date
taken from the patch), so every job rebuilds the same SHA instead of passing commits
between jobs. Fork tags and their release records are the only state: a published tag
whose tree equals the candidate's is that release, and an unpublished tag at the
candidate commit is resumed. Regenerate a patch from a commit with

    git format-patch --no-signature --stdout -1 <commit> | sed 's/[ ]*$//' > <patch>

Stripping trailing spaces keeps the file within scripts/check_style.py; git apply reads
an empty line as an empty context line.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NoReturn, TypedDict

UPSTREAM_REPO = "tenstorrent/ttsim"
UPSTREAM_URL = f"https://github.com/{UPSTREAM_REPO}"
PATCH_DIR = Path(__file__).resolve().parents[1] / "patches"
LEGACY_TAGS = {"v1.16.0", "v1.17.1"}
PATCH_BASES = ("v1.18.0",)
CANDIDATE_DIR = "candidate"
COMMITTER = {
    "GIT_COMMITTER_NAME": "github-actions[bot]",
    "GIT_COMMITTER_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
}
# The libraries a release must carry; the multi-chip ones are published too when built
REQUIRED_LIBS = ["libttsim_wh.so", "libttsim_bh.so"]
LEGACY_SUMS = "SHA256SUMS"
VERSION = re.compile(r"v\d+\.\d+\.\d+")
FORK_VERSION = re.compile(r"v\d+\.\d+\.\d+-conda\.\d+")
NETWORK_ATTEMPTS = 3


class Asset(TypedDict):
    """An uploaded release asset as the GitHub API reports it."""

    name: str
    size: int
    digest: str | None


class Release(TypedDict):
    """The fields of a GitHub release that the controller reads."""

    id: int
    tag_name: str
    draft: bool
    prerelease: bool
    assets: list[Asset]


def die(msg: str) -> NoReturn:
    """Print an error and fail the job."""
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def log(msg: str) -> None:
    """Print progress to stderr, keeping stdout for step outputs."""
    print(msg, file=sys.stderr)


def run(
    *cmd: str,
    cwd: str = ".",
    env: dict[str, str] | None = None,
    attempts: int = 1,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run cmd and return its result.

    Network commands retry, so a transient failure does not fail the run.
    """
    attempt = 1
    while True:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            env={**os.environ, **(env or {})},
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 or attempt >= attempts:
            break
        log(f"retrying after: {' '.join(cmd)}: {result.stderr.strip()}")
        time.sleep(10 * attempt)
        attempt += 1
    if check and result.returncode != 0:
        die(f"{' '.join(cmd)} failed:\n{result.stderr.strip()}")
    return result


def git(*args: str, cwd: str = ".") -> str:
    """Run git and return its stripped output."""
    return run("git", *args, cwd=cwd).stdout.strip()


def gh_api(path: str, *args: str) -> Release:
    """Call the GitHub API through gh and decode the JSON response."""
    return json.loads(run("gh", "api", path, *args, attempts=NETWORK_ATTEMPTS).stdout)


def list_releases(repo: str) -> list[Release]:
    """List all releases of repo, drafts included when the token may see them."""
    path = f"repos/{repo}/releases?per_page=100"
    pages = json.loads(
        run(
            "gh", "api", path, "--paginate", "--slurp", attempts=NETWORK_ATTEMPTS
        ).stdout
    )
    return [r for page in pages for r in page]


def version(tag: str) -> tuple[int, ...]:
    """Return the numeric parts of tag for ordering."""
    return tuple(int(x) for x in re.findall(r"\d+", tag))


def select_tag(tag: str) -> str:
    """Return tag, or the highest upstream vX.Y.Z release when tag is empty.

    Only published, non-prerelease releases count, and a given tag must be one.
    """
    tags = [
        r["tag_name"]
        for r in list_releases(UPSTREAM_REPO)
        if not r["draft"] and not r["prerelease"] and VERSION.fullmatch(r["tag_name"])
    ]
    if tag:
        if tag not in tags:
            die(f"{tag} is not a published vX.Y.Z release of {UPSTREAM_REPO}")
        return tag
    if not tags:
        die(f"{UPSTREAM_REPO} has no published vX.Y.Z release")
    return max(tags, key=version)


def resolve_upstream(tag: str) -> str:
    """Return the commit that the upstream tag points to."""
    refs = run(
        "git",
        "ls-remote",
        UPSTREAM_URL,
        f"refs/tags/{tag}",
        f"refs/tags/{tag}^{{}}",
        attempts=NETWORK_ATTEMPTS,
    ).stdout
    shas = {ref: sha for sha, ref in (line.split("\t") for line in refs.splitlines())}
    sha = shas.get(f"refs/tags/{tag}^{{}}") or shas.get(f"refs/tags/{tag}")
    if not sha:
        die(f"{UPSTREAM_REPO} has no tag {tag}")
    return sha


def patch_for_tag(tag: str) -> Path:
    """Use the newest patch at or before the tag within the same major version."""
    if tag in LEGACY_TAGS:
        return PATCH_DIR / tag / "unit-tick.patch"
    if VERSION.fullmatch(tag):
        target = version(tag)
        for base in sorted(PATCH_BASES, key=version, reverse=True):
            start = version(base)
            if start[0] == target[0] and start <= target:
                return PATCH_DIR / base / "unit-tick.patch"
    die(f"no unit-tick patch for upstream {tag}; see fork/README.md")


def edits(diff: str) -> list[str]:
    """Keep file names and changed lines, ignoring mail headers and context."""
    return [
        line
        for line in diff.partition("diff --git ")[2].splitlines()
        if line.startswith(("+", "-"))
    ]


def make_candidate(tag: str, upstream_sha: str) -> str:
    """Allow context drift only if the candidate makes exactly the patch edits."""
    patch = patch_for_tag(tag)
    run(
        "git",
        "fetch",
        "--no-tags",
        UPSTREAM_URL,
        upstream_sha,
        attempts=NETWORK_ATTEMPTS,
    )
    git("worktree", "add", "--detach", CANDIDATE_DIR, upstream_sha)
    applied = run(
        "git",
        "am",
        "--3way",
        "--committer-date-is-author-date",
        str(patch),
        cwd=CANDIDATE_DIR,
        env=COMMITTER,
        check=False,
    )
    if applied.returncode != 0:
        git("am", "--abort", cwd=CANDIDATE_DIR)
        if (
            run(
                "git",
                "apply",
                "--check",
                "--reverse",
                str(patch),
                cwd=CANDIDATE_DIR,
                check=False,
            ).returncode
            == 0
        ):
            die(
                f"upstream {tag} ({upstream_sha}) already contains the patch; "
                f"retire or rewrite {patch}"
            )
        die(
            f"{patch} does not apply to upstream {tag} ({upstream_sha}):\n"
            f"{applied.stdout}{applied.stderr}"
        )
    diff = run(
        "git", "diff", "--no-color", upstream_sha, "HEAD", cwd=CANDIDATE_DIR
    ).stdout
    expected = edits(patch.read_text(encoding="utf-8"))
    if not expected or edits(diff) != expected:
        die(f"upstream {tag} ({upstream_sha}) needs review: edits differ from {patch}")
    return git("rev-parse", "HEAD", cwd=CANDIDATE_DIR)


def is_published(repo: str, tag: str) -> bool:
    """Return whether tag is a public release.

    Tokens with enough access may see drafts here too.
    """
    result = run(
        "gh",
        "api",
        f"repos/{repo}/releases/tags/{tag}",
        attempts=NETWORK_ATTEMPTS,
        check=False,
    )
    if result.returncode == 0:
        return not json.loads(result.stdout)["draft"]
    if "HTTP 404" in result.stderr:
        return False
    die(f"cannot read release {tag}: {result.stderr.strip()}")


def plan(args: argparse.Namespace) -> None:
    """Print the plan as GitHub step outputs.

    release_tag is empty when the candidate is already released.
    """
    repo = os.environ["GITHUB_REPOSITORY"]
    tag = select_tag(args.tag)
    upstream_sha = resolve_upstream(tag)
    candidate = make_candidate(tag, upstream_sha)
    tree = git("rev-parse", f"{candidate}^{{tree}}")
    pattern = f"refs/tags/{tag}-conda.*"
    run(
        "git",
        "fetch",
        "--no-tags",
        f"https://github.com/{repo}",
        f"+{pattern}:{pattern}",
        attempts=NETWORK_ATTEMPTS,
    )
    numbers = sorted(
        int(m[1])
        for t in git("tag", "--list", f"{tag}-conda.*").split()
        if (m := re.fullmatch(rf"{re.escape(tag)}-conda\.(\d+)", t))
    )
    release_tag = f"{tag}-conda.{numbers[-1] + 1 if numbers else 1}"
    for n in numbers:
        fork_tag = f"{tag}-conda.{n}"
        # Every fork tag is one patch commit on its upstream base. Refuse a moved
        # upstream tag.
        if git("rev-parse", f"{fork_tag}^") != upstream_sha:
            die(f"upstream {tag} no longer matches the base of {fork_tag}")
        if git("rev-parse", f"{fork_tag}^{{tree}}") != tree:
            continue
        if is_published(repo, fork_tag):
            log(f"{fork_tag} already releases upstream {tag} ({upstream_sha})")
            release_tag = ""
        elif git("rev-parse", f"{fork_tag}^{{commit}}") == candidate:
            log(f"{fork_tag} was tagged but not published; resuming it")
            release_tag = fork_tag
        else:
            die(
                f"{fork_tag} holds the candidate source at another commit than "
                f"{candidate} and is not published"
            )
        break
    log(
        f"upstream {tag} ({upstream_sha}), candidate {candidate}, "
        f"release {release_tag or 'none'}"
    )
    print(f"upstream_tag={tag}")
    print(f"upstream_sha={upstream_sha}")
    print(f"candidate={candidate}")
    print(f"release_tag={release_tag}")


def candidate(args: argparse.Namespace) -> None:
    """Rebuild the planned candidate and check that its SHA matches the plan."""
    sha = make_candidate(args.upstream_tag, args.upstream_sha)
    if sha != args.candidate:
        die(f"rebuilt candidate {sha} differs from the planned {args.candidate}")


def sha256(path: Path) -> str:
    """Return the hex SHA-256 of the file at path."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_assets(release: Release, files: list[Path]) -> None:
    """Fail unless the release assets match files by name, size, and digest."""
    uploaded = {
        a["name"]: (a["size"], a.get("digest"))
        for a in release["assets"]
        if release["draft"] or a["name"] != LEGACY_SUMS
    }
    expected = {
        path.name: (path.stat().st_size, f"sha256:{sha256(path)}") for path in files
    }
    if uploaded != expected:
        die(
            f"release {release['tag_name']} assets {uploaded} "
            f"differ from the built {expected}"
        )


def release_files(dist: Path) -> list[Path]:
    """Check the required libraries and Conda package, and return the files."""
    files = sorted(path for path in dist.iterdir() if path.name != LEGACY_SUMS)
    for name in REQUIRED_LIBS:
        path = dist / name
        if not path.is_file() or path.stat().st_size == 0:
            die(f"{name} is missing or empty")
    packages = [path for path in files if path.suffix == ".conda"]
    if (
        len(packages) != 1
        or not packages[0].is_file()
        or packages[0].stat().st_size == 0
    ):
        die(
            f"expected one non-empty conda package in {dist}, "
            f"found {[p.name for p in packages]}"
        )
    return files


def release_notes(args: argparse.Namespace, repo: str, control: str) -> str:
    """Record the upstream source, patch, and build configuration."""
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    project = f"{server}/{repo}"
    patch = patch_for_tag(args.upstream_tag)
    patch_path = patch.relative_to(Path(__file__).resolve().parents[2]).as_posix()
    run_id = (
        os.environ.get("GITHUB_RUN_ID")
        if os.environ.get("GITHUB_ACTIONS") == "true"
        else None
    )
    build = (
        f"Built in [GitHub Actions]({project}/actions/runs/{run_id})"
        if run_id
        else "Built locally"
    )
    return (
        f"{build} from ttsim {args.upstream_tag} "
        f"({UPSTREAM_REPO}@{args.upstream_sha[:7]}) "
        f"with the [unit-tick patch]({project}/blob/{control}/{patch_path}).\n"
    )


def publish(args: argparse.Namespace) -> None:
    """Tag the candidate and publish the built libraries.

    A draft left by an interrupted run is resumed.
    """
    repo = os.environ["GITHUB_REPOSITORY"]
    files = release_files(Path(args.dist))

    candidate(args)
    # Without --force, the push fails rather than moves a tag that points elsewhere
    run(
        "git",
        "push",
        "origin",
        f"{args.candidate}:refs/tags/{args.release_tag}",
        attempts=NETWORK_ATTEMPTS,
    )

    releases = list_releases(repo)
    release = next((r for r in releases if r["tag_name"] == args.release_tag), None)
    if release and not release["draft"]:
        verify_assets(release, files)
        log(f"{args.release_tag} is already published; leaving it as is")
        return
    notes = release_notes(args, repo, git("rev-parse", "HEAD"))
    paths = [str(path) for path in files]
    # A draft left by an interrupted run is not public yet, so its assets and notes may
    # be replaced
    if release:
        if any(asset["name"] == LEGACY_SUMS for asset in release["assets"]):
            run(
                "gh",
                "release",
                "delete-asset",
                args.release_tag,
                LEGACY_SUMS,
                "--repo",
                repo,
                "--yes",
            )
        run(
            "gh",
            "release",
            "upload",
            args.release_tag,
            *paths,
            "--repo",
            repo,
            "--clobber",
            attempts=NETWORK_ATTEMPTS,
        )
        gh_api(
            f"repos/{repo}/releases/{release['id']}",
            "-X",
            "PATCH",
            "-f",
            f"body={notes}",
        )
    else:
        with tempfile.TemporaryDirectory() as directory:
            notes_path = Path(directory) / "notes.md"
            notes_path.write_text(notes, encoding="utf-8", newline="\n")
            run(
                "gh",
                "release",
                "create",
                args.release_tag,
                *paths,
                "--repo",
                repo,
                "--draft",
                "--verify-tag",
                "--title",
                args.release_tag,
                "--notes-file",
                str(notes_path),
            )
        release = next(
            r for r in list_releases(repo) if r["tag_name"] == args.release_tag
        )

    release = gh_api(f"repos/{repo}/releases/{release['id']}")
    verify_assets(release, files)

    # A backfilled older version must not take the latest label from a newer one
    newest = max(
        (
            r["tag_name"]
            for r in releases
            if not r["draft"] and FORK_VERSION.fullmatch(r["tag_name"])
        ),
        key=version,
        default=None,
    )
    make_latest = newest is None or version(args.release_tag) > version(newest)
    gh_api(
        f"repos/{repo}/releases/{release['id']}",
        "-X",
        "PATCH",
        "-F",
        "draft=false",
        "-f",
        f"make_latest={str(make_latest).lower()}",
    )
    log(f"published {args.release_tag}{' as latest' if make_latest else ''}")


def main() -> None:
    """Parse the command line and run the selected command."""
    parser = argparse.ArgumentParser(
        description="Plan, rebuild, and publish fork releases of upstream ttsim tags."
    )
    commands = parser.add_subparsers(required=True)
    p = commands.add_parser(
        "plan",
        help="pick the upstream tag and the release to make, as GitHub step outputs",
    )
    p.add_argument(
        "tag",
        nargs="?",
        default="",
        help="upstream vX.Y.Z tag; defaults to the highest release",
    )
    p.set_defaults(func=plan)
    p = commands.add_parser(
        "candidate", help=f"rebuild the planned candidate in ./{CANDIDATE_DIR}"
    )
    for name in ("upstream_tag", "upstream_sha", "candidate"):
        p.add_argument(name)
    p.set_defaults(func=candidate)
    p = commands.add_parser(
        "publish", help="tag the candidate and publish the built libraries in dist"
    )
    for name in ("release_tag", "upstream_tag", "upstream_sha", "candidate", "dist"):
        p.add_argument(name)
    p.set_defaults(func=publish)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
