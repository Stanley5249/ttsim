# ttsim fork releases

The [Release workflow](../.github/workflows/release.yml) checks the latest upstream release daily. To test or backfill a supported version, run the workflow with its upstream tag. Set `validate_only` to build, test, and package without publishing. Published tags and assets are immutable. The [fork release page](https://github.com/Stanley5249/ttsim/releases) lists assets and their provenance. The [upstream guide](../README.md) covers simulator usage.

Use the [`tenstorrent` skill](https://github.com/Stanley5249/tt-skills/blob/main/skills/tenstorrent/SKILL.md) for interpreting simulator traces. Review changes to fork documentation with `unslop` when available.

## Prerequisites

- [Pixi](https://pixi.prefix.dev/latest/installation/) for the build toolchain and the dev tools.
- [gh](https://cli.github.com/), authenticated for GitHub reads, to plan and publish.
- [just](https://just.systems/) and [Bun](https://bun.sh/) for the shared checks; Bun runs oxfmt.
- [rattler-build](https://rattler-build.prefix.dev/), only to package locally.

Install the global tools with `pixi global install gh just bun rattler-build`. Run the dev tools in `fork/` with `pixi run`, such as `pixi run pytest`.

## Patch maintenance

| Upstream tags | Patch                                            |
| ------------- | ------------------------------------------------ |
| `v1.16.0`     | [v1.16.0 patch](patches/v1.16.0/unit-tick.patch) |
| `v1.17.1`     | [v1.17.1 patch](patches/v1.17.1/unit-tick.patch) |
| `v1.18.0`     | [v1.18.0 patch](patches/v1.18.0/unit-tick.patch) |

All patches give each Tensix tile and eth core one step per clock and cover the Wormhole FP32 reload workaround (TEN-3868). Release notes record the patch blob and build commit.

For a new upstream tag, try the latest patch. If it conflicts, port it with `git am -3` and regenerate the patch using the command in [release.py](scripts/release.py). Add the tag and patch path to `PATCHES` in the same script. Drop an older tag and its patch once no consumer needs it rebuilt; its published releases stay.

## Build and test

Run `just fork/check` from the repository root, or `just check` in `fork/`, to check formatting, lint, types, and release decisions; `just fork/fmt` formats only fork-owned files, which the root `.oxfmtrc.json` lists. The [Build workflow](../.github/workflows/build.yml) builds the latest upstream candidate by default and checks the wall clock on Wormhole and Blackhole.

To build locally, run these from the repository root. Replace the tag to test a different supported version.

```sh
GITHUB_REPOSITORY=Stanley5249/ttsim fork/scripts/release.py plan v1.18.0
(cd fork && pixi run build -- -j 4)
```

Use a fresh candidate, or run `pixi run build -- -c` after a toolchain change. Remove the candidate before running `plan` again with `git worktree remove candidate`. Add `--force` if build outputs remain. The [FP32 probe](tests/test_fp32_reload.py) runs in a separate TTNN environment when the FP32 patch changes.

## Conda package

The [Conda recipe](conda/recipe.yaml) packages the standalone libraries from the build. Both release formats require an x86-64-v3 CPU and glibc 2.34 or newer. TT-Metal consumers provide their own `soc_descriptor.yaml` beside the simulator library.

For local packaging, set `TTSIM_DIST` to the absolute path of the directory of collected `libttsim_<variant>.so` files and `RELEASE_TAG` to the fork tag (use `<upstream-tag>-conda.0` for local validation).

```sh
rattler-build build --recipe fork/conda/recipe.yaml --output-dir conda
```

To verify a downloaded asset, run `gh release verify-asset <fork-tag> <file> --repo Stanley5249/ttsim`.

To publish locally, use a pushed fork checkout and an authenticated `gh`. Put the Conda package beside the collected libraries in a release directory. Remove the candidate worktree, then pass the four values from `plan` and the release directory to `release.py publish`:

```sh
GITHUB_REPOSITORY=Stanley5249/ttsim fork/scripts/release.py publish \
  <release-tag> <upstream-tag> <upstream-sha> <candidate-sha> <dist-directory>
```

Publishing in CI requires the GitHub App configured in the Release workflow (`RELEASE_APP_ID` and `RELEASE_APP_PRIVATE_KEY`). The app needs Contents and Workflows write access because a release tag may include different workflow files from the default branch.
