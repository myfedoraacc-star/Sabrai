#!/usr/bin/env bash
# Installs sabr for the current user. Safe to run again. No root needed.
set -euo pipefail
src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
dest="${XDG_DATA_HOME:-$HOME/.local/share}/sabr"
bin="$HOME/.local/bin"
# Tarteel's Quran speech model (Apache 2.0), converted for faster-whisper, pinned to one exact version.
repo="https://huggingface.co/hkhan0327/faster-whisper-base-ar-quran/resolve/b704f0275faa945b52c01180a1f579d2cee119fd"
sum="b47c0fc7cd202c24ad4c7816e29d06c7d37c3761c1dcc91690796227df01dfa0"

command -v python3 >/dev/null || { echo "Install python3 first."; exit 1; }
command -v curl >/dev/null || { echo "Install curl first."; exit 1; }
command -v parec >/dev/null || command -v arecord >/dev/null || command -v ffmpeg >/dev/null ||
  { echo "Install a recorder first: parec (Debian/Ubuntu/Fedora: pulseaudio-utils, Arch: libpulse) or arecord (alsa-utils)."; exit 1; }

mkdir -p "$dest/app/tools" "$dest/model" "$bin"
cp "$src"/{sabr.py,quran.json,AmiriQuran-Regular.ttf,OFL.txt,README.md} "$dest/app/"
cp "$src/tools/build_words.py" "$dest/app/tools/"

echo "Installing Python libraries..."
python3 -m venv "$dest/venv" || { echo "On Debian or Ubuntu: sudo apt install python3-venv, then run this again."; exit 1; }
"$dest/venv/bin/pip" install -q --upgrade "faster-whisper>=1.2,<2" "pillow>=11" numpy
"$dest/venv/bin/python" -c 'from PIL import features; raise SystemExit(not features.check("raqm"))' ||
  echo "Note: install your distro's fribidi package (Debian/Ubuntu: libfribidi0), sabr needs it to draw Arabic."

for f in config.json preprocessor_config.json tokenizer.json vocabulary.json; do
  curl -fsSL -o "$dest/model/$f" "$repo/$f"
done
if ! echo "$sum  $dest/model/model.bin" | sha256sum -c --status 2>/dev/null; then
  echo "Downloading the speech model (76 MB)..."
  curl -fL --progress-bar -o "$dest/model/model.part" "$repo/model.bin"
  echo "$sum  $dest/model/model.part" | sha256sum -c --status || { rm -f "$dest/model/model.part"; echo "The model download was damaged. Run this again."; exit 1; }
  mv "$dest/model/model.part" "$dest/model/model.bin"
fi

printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$dest/venv/bin/python" "$dest/app/sabr.py" > "$bin/sabr"
chmod +x "$bin/sabr"
echo "Done. Open kitty and type: sabr"
case ":$PATH:" in *":$bin:"*) ;; *) echo "If it isn't found, add $bin to your PATH (fish: fish_add_path $bin)";; esac
