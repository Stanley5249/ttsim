# ttsim fork

This fork gives each Tensix tile and Ethernet core one step per clock. Consecutive steps on a core have distinct timestamps. It also works around the Wormhole FP32 reload issue ([TEN-3868 probe](tests/test_fp32_reload.py)).

## Use a release

Download the standalone libraries or Conda package from [Releases](https://github.com/Stanley5249/ttsim/releases). Both require an x86-64-v3 CPU and glibc 2.34 or newer.

- Choose `libttsim_wh.so` for one Wormhole chip or `libttsim_wh_x2.so` for an N300 when the release includes it.
- For TT-Metal, put the matching `soc_descriptor.yaml` beside the simulator library.
- For other workloads, follow the [upstream guide](../README.md).

Use simulator ticks to check execution order. Measure latency on hardware.

To verify an asset, use `gh release verify-asset <fork-tag> <file> --repo Stanley5249/ttsim`.

## Patch maintenance

Starting with v1.18.0, the [release planner](scripts/release.py) uses the newest patch at or before the upstream version within the same major version. Compatible releases need no PR. Earlier releases require an exact match in `LEGACY_TAGS`.

If surrounding lines change, Git tries a three-way merge. The planner checks that the same files gain and lose the same lines. A conflict or a patch that upstream has partly or fully adopted stops the release.

Review the upstream changes and port only what is still needed. Save the result as `fork/patches/<tag>/unit-tick.patch` with the command at the top of the script. Add the first tag that needs it to `PATCH_BASES`. Keep earlier patches for rebuilds. Review the patch again at each new major version.

## Build and test

[Install Pixi](https://pixi.prefix.dev/latest/installation/) and run the checks from the repository root.

```sh
pixi global install just bun
just fork/check
```

Use `just fork/fmt` to format fork files. To run only the release tests, use `pixi run pytest` in `fork/`.

### Build a candidate locally

Use Python 3.10 or newer and authenticate the [GitHub CLI](https://cli.github.com/) for reads. Replace the example tag with the version you want to test.

```sh
pixi global install gh
gh auth status
GITHUB_REPOSITORY=Stanley5249/ttsim fork/scripts/release.py plan v1.18.0
(cd fork && pixi run build -- -j 4)
```

`plan` creates `candidate/` at the repository root. The build writes `libttsim.so` under `candidate/src/_out/<variant>/`. Follow the [Collect Libraries step](../.github/workflows/build.yml) to copy and rename the files for packaging.

After a toolchain change, start with a fresh candidate or run `pixi run build -- -c` in `fork/`. Before repeating `plan`, check the candidate for work you need to keep, then run `git worktree remove candidate`. Use `--force` only for disposable build outputs.

When the FP32 patch changes, run the [FP32 probe](tests/test_fp32_reload.py) in a separate TTNN environment.

The [Build workflow](../.github/workflows/build.yml) checks the wall clock on Wormhole and Blackhole.

## Conda package

The [recipe](conda/recipe.yaml) packages the standalone libraries. Export these variables before building.

- `TTSIM_DIST` is the absolute path to the directory of collected `libttsim_<variant>.so` files.
- `RELEASE_TAG` is the fork tag. Use `<upstream-tag>-conda.0` for local validation.

```sh
pixi global install rattler-build
rattler-build build --recipe fork/conda/recipe.yaml --output-dir conda
```

## Releases

The [Release workflow](../.github/workflows/release.yml) checks the latest upstream release daily. To backfill a supported version, dispatch the workflow with its upstream tag. Set `validate_only` to build, test and package without publishing.

### Publish locally

Use a pushed checkout and a GitHub account with write access. Published tags and assets are immutable.

1. Check the output of `plan`. Stop if `release_tag` is empty because the build is already published.
2. Put the Conda package beside the collected libraries in a release directory and remove the candidate worktree.
3. Set `DIST_DIRECTORY` to the release directory and paste the four assignments printed by `plan` into the same shell after checking their values.

```sh
GITHUB_REPOSITORY=Stanley5249/ttsim fork/scripts/release.py publish \
  "${release_tag:?}" "${upstream_tag:?}" "${upstream_sha:?}" "${candidate:?}" "${DIST_DIRECTORY:?}"
```

### Publish in CI

The release job requires the GitHub App configured in the Release workflow (`RELEASE_APP_ID` and `RELEASE_APP_PRIVATE_KEY`). The app needs Contents and Workflows write access because a release tag may include different workflow files from the default branch.
