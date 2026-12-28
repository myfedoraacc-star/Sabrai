#!/usr/bin/env bash
# Installs sabr for the current user. Safe to run again. No root needed.
set -euo pipefail
src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
dest="${XDG_DATA_HOME:-$HOME/.local/share}/sabr"
bin="$HOME/.local/bin"
# Two speech models, each pinned to one exact version: a fast one that listens live, and a larger one for harakat.
fast_url="https://huggingface.co/Abdou/quran-asr-small/resolve/8671b275faf7169c20d2c852520a056c4c4b8cfa/model.int8.onnx"
fast_sum="88f9df290d57b8890275d79187b77515aeeb12626a42bc76cbd0f8bfcaff00f0"
harakat_url="https://huggingface.co/mrmuminov/quran-fastconformer-ctc-ar/resolve/8610befc93003013c54570f3c0b5319111dc0d35/onnx/model_int8.onnx"
harakat_sum="acfecea696b8ab2e99cf40cd7463bc3a4e323a4771dd7e54db372d076d51a97c"

get() {  # url, checksum, file, description
  echo "$2  $3" | sha256sum -c --status 2>/dev/null && return
  echo "Downloading $4..."
  curl -fL --progress-bar -o "$3.part" "$1"
  echo "$2  $3.part" | sha256sum -c --status || { rm -f "$3.part"; echo "That download was damaged. Run this again."; exit 1; }
  mv "$3.part" "$3"
}

command -v python3 >/dev/null || { echo "Install python3 first."; exit 1; }
command -v curl >/dev/null || { echo "Install curl first."; exit 1; }
command -v parec >/dev/null || command -v arecord >/dev/null || command -v ffmpeg >/dev/null ||
  { echo "Install a recorder first: parec (Debian/Ubuntu/Fedora: pulseaudio-utils, Arch: libpulse) or arecord (alsa-utils)."; exit 1; }

mkdir -p "$dest/app" "$dest/model" "$bin"
cp "$src"/{sabr.py,harakat.py,study.py,quran.json,sources.json,AmiriQuran-Regular.ttf,OFL.txt,README.md} "$dest/app/"

echo "Installing Python libraries..."
python3 -m venv --clear "$dest/venv" || { echo "On Debian or Ubuntu: sudo apt install python3-venv, then run this again."; exit 1; }
"$dest/venv/bin/pip" install -q --upgrade onnxruntime "pillow>=11" numpy
"$dest/venv/bin/python" -c 'from PIL import features; raise SystemExit(not features.check("raqm"))' ||
  echo "Note: install your distro's fribidi package (Debian/Ubuntu: libfribidi0), sabr needs it to draw Arabic."

get "$fast_url" "$fast_sum" "$dest/model/quran-asr-small.int8.onnx" "the live speech model (36 MB)"
get "$harakat_url" "$harakat_sum" "$dest/model/quran-harakat.int8.onnx" "the harakat model (174 MB)"
# The first version's model, no longer used.
rm -f "$dest/model/"{model.bin,config.json,preprocessor_config.json,tokenizer.json,vocabulary.json}

echo "Checking both models on this computer..."
(cd "$dest/app" && "$dest/venv/bin/python" -c '
import time, numpy as np, harakat, sabr
sound = np.random.default_rng(0).normal(0, 0.01, 80000).astype(np.float32)
def speed(name, listen):
    listen(sound); start = time.time(); listen(sound)
    print(f"  {name}: works, 5 seconds of sound takes {time.time() - start:.2f} s")
speed("live model", sabr.load_model())
try: speed("harakat model", harakat.load(sabr.DATA / "model" / "quran-harakat.int8.onnx"))
except Exception as e: print("  harakat model: does not run here, so harakat will not be checked:", e)')

command -v mpv >/dev/null || command -v ffplay >/dev/null || echo "Note: install mpv to listen to reciters."

printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$dest/venv/bin/python" "$dest/app/sabr.py" > "$bin/sabr"
chmod +x "$bin/sabr"
echo "Done. Open kitty and type: sabr"
case ":$PATH:" in *":$bin:"*) ;; *) echo "If it isn't found, add $bin to your PATH (fish: fish_add_path $bin)";; esac
