# Installs Sabr for the current user on Windows. Safe to run again. No administrator rights needed.
# Run it with Install-Sabr.bat (double-click), or: powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # the progress bar makes large downloads very slow in Windows PowerShell
$src = $PSScriptRoot
$dest = Join-Path $env:USERPROFILE ".local\share\sabr"
$bin = Join-Path $env:USERPROFILE ".local\bin"
$py = Join-Path $dest "venv\Scripts\python.exe"

# The same two pinned speech models as install.sh, checked by SHA-256.
$fastUrl = "https://huggingface.co/Abdou/quran-asr-small/resolve/8671b275faf7169c20d2c852520a056c4c4b8cfa/model.int8.onnx"
$fastSum = "88f9df290d57b8890275d79187b77515aeeb12626a42bc76cbd0f8bfcaff00f0"
$harakatUrl = "https://huggingface.co/mrmuminov/quran-fastconformer-ctc-ar/resolve/8610befc93003013c54570f3c0b5319111dc0d35/onnx/model_int8.onnx"
$harakatSum = "acfecea696b8ab2e99cf40cd7463bc3a4e323a4771dd7e54db372d076d51a97c"

function Get-Model($url, $sum, $file, $what) {
    if ((Test-Path $file) -and ((Get-FileHash $file -Algorithm SHA256).Hash.ToLower() -eq $sum)) { return }
    Write-Host "Downloading $what..."
    $part = "$file.part"
    Invoke-WebRequest -Uri $url -OutFile $part -UseBasicParsing
    if ((Get-FileHash $part -Algorithm SHA256).Hash.ToLower() -ne $sum) {
        Remove-Item $part -Force
        throw "That download was damaged. Run the installer again."
    }
    Move-Item -Force $part $file
}

# Find Python 3 (the py launcher from python.org, or python on PATH).
if (Get-Command py -ErrorAction SilentlyContinue) { $pyExe = "py"; $pyArgs = @("-3") }
elseif (Get-Command python -ErrorAction SilentlyContinue) { $pyExe = "python"; $pyArgs = @() }
else { throw "Install Python 3.12 from python.org first, and tick 'Add python.exe to PATH'." }

New-Item -ItemType Directory -Force -Path "$dest\app", "$dest\model", $bin | Out-Null
Copy-Item -Force (Join-Path $src "sabr.py"), (Join-Path $src "harakat.py"), (Join-Path $src "study.py"), (Join-Path $src "winui.py"),
    (Join-Path $src "quran.json"), (Join-Path $src "sources.json"), (Join-Path $src "AmiriQuran-Regular.ttf"),
    (Join-Path $src "OFL.txt"), (Join-Path $src "README.md") -Destination "$dest\app"

Write-Host "Installing Python libraries..."
& $pyExe @pyArgs -m venv --clear "$dest\venv"
& $py -m pip install -q --upgrade onnxruntime "pillow>=11" numpy sounddevice
if ($LASTEXITCODE -ne 0) { throw "Installing the Python libraries failed. Check your internet connection and run the installer again." }
& $py -c "from PIL import features; raise SystemExit(not features.check('raqm'))"
if ($LASTEXITCODE -ne 0) { Write-Host "Note: Arabic shaping (Raqm) is missing from Pillow here. Run: $py -m pip install --force-reinstall pillow" }

Get-Model $fastUrl $fastSum "$dest\model\quran-asr-small.int8.onnx" "the live speech model (36 MB)"
Get-Model $harakatUrl $harakatSum "$dest\model\quran-harakat.int8.onnx" "the harakat model (174 MB)"

# Check both models run on this computer, as install.sh does.
Write-Host "Checking both models on this computer..."
$check = @'
import time, numpy as np, harakat, sabr
sound = np.random.default_rng(0).normal(0, 0.01, 80000).astype(np.float32)
def speed(name, listen):
    listen(sound); start = time.time(); listen(sound)
    print(f"  {name}: works, 5 seconds of sound takes {time.time() - start:.2f} s")
speed("live model", sabr.load_model())
try: speed("harakat model", harakat.load(sabr.DATA / "model" / "quran-harakat.int8.onnx"))
except Exception as e: print("  harakat model: does not run here, so harakat will not be checked:", e)
'@
Set-Content -Path "$dest\app\check.py" -Value $check -Encoding UTF8
Push-Location "$dest\app"
& $py check.py
Pop-Location
Remove-Item "$dest\app\check.py" -Force

# The sabr command: a small launcher in %USERPROFILE%\.local\bin, added to your PATH.
Set-Content -Path (Join-Path $bin "sabr.cmd") -Value "@echo off`r`n`"$py`" `"$dest\app\sabr.py`" %*" -Encoding ASCII
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not (($userPath -split ";") -contains $bin)) {
    [Environment]::SetEnvironmentVariable("Path", (($userPath, $bin) -join ";").TrimStart(";"), "User")
    Write-Host "Added $bin to your PATH. Open a new terminal for it to work."
}

if (-not (Get-Command mpv -ErrorAction SilentlyContinue)) {
    Write-Host "Note: to listen to reciters, install mpv (for example: winget install mpv)."
}
Write-Host "Done. Open a new terminal and type: sabr"
