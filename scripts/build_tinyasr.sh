#!/bin/sh
# Fetch just the pinned sources and Russian model set. Runtime needs no downloads.
set -eu
revision=8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0
destination=${1:?Specify a private installation directory}
scripts=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$destination"
destination=$(cd "$destination" && pwd)
src="$destination/source"
mkdir -p "$src"

if [ -n "${TINYASR_SOURCE:-}" ]; then
    test "$(git -C "$TINYASR_SOURCE" rev-parse HEAD)" = "$revision"
    git -C "$TINYASR_SOURCE" archive "$revision" src include Cargo.toml README.md LICENSE \
        LICENSE-EXCEPTION.md models/en-ru-uk.tzf.gz models/silero_vad.onnx.gz | tar -x -C "$src"
else
    checkout=$(mktemp -d)
    git -C "$checkout" init -q
    git -C "$checkout" remote add origin https://github.com/dkaraush/tinyasr.git
    git -C "$checkout" config remote.origin.promisor true
    git -C "$checkout" config remote.origin.partialclonefilter blob:none
    git -C "$checkout" fetch -q --no-tags --depth=1 --filter=blob:none origin "$revision"
    git -C "$checkout" restore --worktree --source="$revision" -- src include Cargo.toml \
        README.md LICENSE LICENSE-EXCEPTION.md models/en-ru-uk.tzf.gz models/silero_vad.onnx.gz
    cp -R "$checkout"/src "$checkout"/include "$checkout"/models "$checkout"/Cargo.toml \
        "$checkout"/README.md "$checkout"/LICENSE* "$src/"
    rm -rf -- "$checkout"
fi

cd "$src"
if command -v sha256sum >/dev/null 2>&1; then
    check() { sha256sum -c -; }
else
    check() { shasum -a 256 -c -; }
fi
check <<'DIGESTS'
5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53  models/en-ru-uk.tzf.gz
4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13  models/silero_vad.onnx.gz
DIGESTS
# Also supply the corresponding source, model files and licenses with the worker.
cp "$scripts/tinyasr_worker.rs" "$scripts/build_tinyasr.sh" .
rustc --edition=2024 --crate-name tinyasr --crate-type rlib --cfg 'feature="std"' \
    -C opt-level=3 -C panic=abort src/lib.rs -o libtinyasr.rlib
rustc --edition=2024 --extern tinyasr=libtinyasr.rlib -C opt-level=3 -C panic=abort \
    -C strip=symbols tinyasr_worker.rs -o "$destination/tinyasr-worker"
rm -f libtinyasr.rlib
gzip -dc models/en-ru-uk.tzf.gz > "$destination/en-ru-uk.tzf"
gzip -dc models/silero_vad.onnx.gz > "$destination/silero_vad.onnx"
printf '%s\n' "$revision" > "$destination/revision"
"$destination/tinyasr-worker" </dev/null
