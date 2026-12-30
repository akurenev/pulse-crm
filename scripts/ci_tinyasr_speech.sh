#!/usr/bin/env bash
# CI only, on native Linux x86_64. Generate synthetic speech outside the CRM image.
# No credentials, customer data, cached audio or uploaded artifacts.
set -euo pipefail
image=${1:?Specify a local Docker image}
scripts=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
(
    cd "$tmp"
    voice=https://huggingface.co/rhasspy/piper-voices/resolve/375a0fe641dea077c2a47b4e9a056d6da521eed3/ru/ru_RU/dmitri/medium
    curl -fsSL --retry 3 --max-time 120 -O https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_x86_64.tar.gz
    for file in ru_RU-dmitri-medium.onnx{,.json}; do
        curl -fsSL --retry 3 --max-time 120 -O "$voice/$file"
    done
    sha256sum -c <<'SHA'
a50cb45f355b7af1f6d758c1b360717877ba0a398cc8cbe6d2a7a3a26e225992  piper_linux_x86_64.tar.gz
f073356ebc4bd0f80c5af58df2953a5988bd5bdab1eb38635ce960b071fbefcb  ru_RU-dmitri-medium.onnx
667ef3117bc642c2892dff7690d8bdc8ca4228aeaa783b2dc1416df632855e0d  ru_RU-dmitri-medium.onnx.json
SHA
    tar -xzf piper_linux_x86_64.tar.gz
    printf '%s\n' 'Сегодня день хорошей погоды. Прошу оформить заявку на ремонт.' |
        ./piper/piper --model ru_RU-dmitri-medium.onnx --noise_scale 0 --noise_w 0 \
            --output_file ru.wav >/dev/null
    docker run --rm -i --pull=never --network=none --entrypoint ffmpeg "$image" \
        -nostdin -v error -i pipe:0 -c:a libopus -f ogg pipe:1 <ru.wav >ru.ogg
)
sh "$scripts/smoke_tinyasr.sh" "$image" "$tmp/ru.ogg"
docker run --rm -i --pull=never --network=none --entrypoint python "$image" \
    -I /app/scripts/smoke_max_workflow.py --speech - < "$tmp/ru.ogg"
