#!/usr/bin/env bash
# Build an Ubuntu 24.04 evaluation installer. Public builds require licence evidence.
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
out="$repo/dist/camrec_0.1_$(dpkg --print-architecture).deb"
public=0
while (($#)); do
  case "$1" in
    --out) out="$2"; shift 2 ;;
    --public) public=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
if [[ -e "$out" ]]; then echo "Output already exists: $out" >&2; exit 2; fi
python="${CAMREC_DEB_PYTHON:-/usr/bin/python3.12}"
if [[ "$python" != /usr/bin/python3.12 ]]; then
  echo 'The Ubuntu installer must be built against /usr/bin/python3.12' >&2; exit 2
fi
if [[ ! -x "$python" ]]; then echo 'Install python3.12 and python3.12-venv first' >&2; exit 2; fi
for tool in dpkg-deb; do command -v "$tool" >/dev/null || { echo "$tool is required" >&2; exit 2; }; done

stage="$(mktemp -d -t camrec-deb.XXXXXX)"
trap 'rm -rf -- "$stage"' EXIT
bundle="$stage/opt/camrec"
mkdir -p "$bundle" "$stage/usr/bin" "$stage/usr/share/applications" "$stage/DEBIAN"
mkdir -p "$stage/usr/share/doc/camrec" "$stage/usr/share/icons/hicolor/scalable/apps"
cp "$repo/src/camrec/ui/assets/camrec.svg" "$stage/usr/share/icons/hicolor/scalable/apps/camrec.svg"
cp "$repo/docs/EXTERNAL_SOFTWARE.md" "$stage/usr/share/doc/camrec/EXTERNAL_SOFTWARE.md"
cp "$repo/docs/LICENSING.md" "$stage/usr/share/doc/camrec/LICENSING.md"
"$python" -m venv --copies "$bundle/runtime"
runtime="$bundle/runtime/bin/python"
# Install exactly the reviewed v0.1 versions so the licence gate can pass.
constraints="$stage/reviewed-constraints.txt"
"$python" -c 'import json, sys; rows = json.load(open(sys.argv[1])); print("\n".join(f"{n}=={v}" for n, v, _ in rows if n != "camrec"))' \
  "$repo/packaging/linux/reviewed_packages_v0.1.json" > "$constraints"
"$runtime" -m pip install -c "$constraints" --upgrade pip
"$runtime" -m pip install -c "$constraints" "$repo[gui,linux]"
site="$("$runtime" -c 'import site; print(site.getsitepackages()[0])')"
for notice in /usr/share/doc/python3.12/copyright /usr/share/doc/python3.12-minimal/copyright /usr/share/doc/libpython3.12-stdlib/copyright; do
  if [[ -f "$notice" ]]; then cp "$notice" "$bundle/runtime/LICENSE.txt"; break; fi
done
if [[ ! -f "$bundle/runtime/LICENSE.txt" ]]; then
  echo 'CPython distribution copyright notice is missing' >&2; exit 2
fi
rm -rf -- "$site/imageio_ffmpeg/binaries"
if [[ -d "$site/pypylon" || -d "$site/PySpin" ]] || find "$bundle" -type f -name '*.cti' -print -quit | grep -q .; then
  echo 'Proprietary camera SDK or GenTL producer found in installer' >&2; exit 2
fi
"$runtime" "$repo/packaging/windows/generate_licenses.py" "$site" "$bundle/THIRD_PARTY_LICENSES"
cp "$repo/LICENSE" "$bundle/LICENSE"
printf '%s\n' '#!/bin/sh' \
  'exec /opt/camrec/runtime/bin/python -m camrec "$@"' > "$stage/usr/bin/camrec"
chmod 755 "$stage/usr/bin/camrec"
cat > "$stage/usr/share/applications/camrec.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name=camrec
Comment=Multi-camera video recorder
Exec=camrec
Icon=camrec
Terminal=true
Categories=AudioVideo;Recorder;
DESKTOP
cat > "$stage/DEBIAN/control" <<CONTROL
Package: camrec
Version: 0.1
Section: video
Priority: optional
Architecture: $(dpkg --print-architecture)
Maintainer: camrec contributors <noreply@github.com>
Depends: python3.12, libegl1, libgl1, libxkbcommon0, libfontconfig1, libdbus-1-3, libglib2.0-0
Homepage: https://github.com/jyotirmay-neuro/camrec
Description: Multi-camera video recorder for experiments
 Record Basler or FLIR cameras individually or in synchronised groups.
 Camera drivers and FFmpeg are installed separately on the recording PC.
CONTROL
if ((public)); then
  "$runtime" "$repo/packaging/linux/prepare_evidence.py" "$bundle"
  "$runtime" "$repo/packaging/windows/check_distribution.py" "$bundle"
fi
mkdir -p "$(dirname "$out")"
dpkg-deb --root-owner-group --build "$stage" "$out"
echo "Built Ubuntu evaluation installer at $out"
