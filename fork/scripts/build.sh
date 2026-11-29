#!/bin/sh
# Run under the Pixi environment. make.py normally uses a system-only PATH.
set -eu
compiler="${CONDA_PREFIX:?Activate the Pixi environment}/bin/g++"
specs=$("$compiler" -print-file-name=builtin.specs)
test -f "$specs"
toolchain=$(realpath "$(dirname "$0")/toolchain")
cd "$1"
shift
exec env -i PATH="$toolchain:$CONDA_PREFIX/bin:/usr/bin:/bin" \
  TTSIM_GXX="$compiler" TTSIM_GCC_SPECS="$specs" LC_ALL=C.UTF-8 TZ=UTC SOURCE_DATE_EPOCH=0 \
  ./make.py --inherit-env "$@" :build
