#!/usr/bin/env bash
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
out="$repo/dist/camrec-linux"
public=0
while (($#)); do
  case "$1" in
    --out) out="$2"; shift 2 ;;
    --public) public=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
if [[ -e "$out" ]]; then echo "Output already exists: $out" >&2; exit 2; fi
python="${CAMREC_BUILD_PYTHON:-python3.12}"
"$python" -m venv "$out/runtime"
"$out/runtime/bin/python" -m pip install --upgrade pip
"$out/runtime/bin/python" -m pip install "$repo[gui]"
site="$("$out/runtime/bin/python" -c 'import site; print(site.getsitepackages()[0])')"
rm -rf -- "$site/imageio_ffmpeg/binaries"
mkdir -p "$out/THIRD_PARTY_LICENSES"
"$out/runtime/bin/python" "$repo/packaging/windows/generate_licenses.py" \
  "$site" "$out/THIRD_PARTY_LICENSES"
cp "$repo/LICENSE" "$out/LICENSE"
printf 'camrec 0.1\n' > "$out/portable.txt"
if find "$out" -type f -name '*.cti' -print -quit | grep -q .; then
  echo 'GenTL producer found in bundle' >&2; exit 2
fi
echo "Built local Linux evaluation directory $out; check notices before distribution"
