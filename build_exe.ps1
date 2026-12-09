$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

Write-Host "=== Compilando Esports_EMG_Studio.exe ===" -ForegroundColor Cyan
$ffmpegPath = python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"
if (-not (Test-Path -LiteralPath $ffmpegPath)) {
    throw "No se encontro el binario de ffmpeg en imageio_ffmpeg."
}
Write-Host "FFmpeg detectado: $ffmpegPath"

# Copia temporal de ffmpeg.exe con nombre fijo para empaquetar dentro del .exe
Copy-Item -LiteralPath $ffmpegPath -Destination ".\ffmpeg.exe" -Force

try {
    $workPath = Join-Path $env:TEMP "esports_emg_pyi_build"
    $tempDist = Join-Path $env:TEMP "esports_emg_pyi_dist"
    python -m PyInstaller `
        --noconfirm `
        --workpath "$workPath" `
        --distpath "$tempDist" `
        --windowed `
        --onedir `
        --name "Esports_EMG_Studio" `
        --add-binary "ffmpeg.exe;." `
        --collect-data "plotly" `
        --hidden-import "serial.tools.list_ports" `
        --hidden-import "matplotlib.backends.backend_tkagg" `
        --hidden-import "scipy.signal" `
        --exclude-module "IPython" `
        --exclude-module "ipykernel" `
        --exclude-module "jupyter" `
        --exclude-module "jupyter_client" `
        --exclude-module "jupyter_core" `
        --exclude-module "jedi" `
        --exclude-module "pandas" `
        --exclude-module "pyarrow" `
        --exclude-module "sklearn" `
        --exclude-module "statsmodels" `
        --exclude-module "seaborn" `
        --exclude-module "streamlit" `
        --exclude-module "altair" `
        --exclude-module "pydeck" `
        --exclude-module "openpyxl" `
        --exclude-module "h5py" `
        --exclude-module "PyQt5" `
        --exclude-module "PyQt6" `
        --exclude-module "PySide6" `
        main.py
    if ($LASTEXITCODE -ne 0) {
        throw "Error durante la compilacion con PyInstaller."
    }
    $targetDist = Join-Path $PSScriptRoot "dist\Esports_EMG_Studio"
    New-Item -ItemType Directory -Force -Path $targetDist | Out-Null
    $srcExe = Join-Path $tempDist "Esports_EMG_Studio\Esports_EMG_Studio.exe"
    $dstExe = Join-Path $targetDist "Esports_EMG_Studio.exe"
    $dstExeAlt = Join-Path $targetDist "Esports_EMG_Studio_v2.exe"
    # Sincroniza librerías internas nuevas (omite archivos sin cambios con /XO)
    & robocopy (Join-Path $tempDist "Esports_EMG_Studio\_internal") (Join-Path $targetDist "_internal") /E /XO /MT:8 /R:1 /W:1 /NFL /NDL /NJH /NJS | Out-Null
    try {
        Copy-Item -LiteralPath $srcExe -Destination $dstExe -Force -ErrorAction Stop
        if (Test-Path -LiteralPath $dstExeAlt) { Remove-Item -LiteralPath $dstExeAlt -Force -ErrorAction SilentlyContinue }
    } catch {
        # Si el usuario tiene el .exe abierto, guarda en _v2.exe para que Abrir_Esports_EMG_Studio.bat lo promueva al cerrar
        Copy-Item -LiteralPath $srcExe -Destination $dstExeAlt -Force
    }
    $global:LASTEXITCODE = 0
}
finally {
    if (Test-Path -LiteralPath ".\ffmpeg.exe") {
        Remove-Item -LiteralPath ".\ffmpeg.exe" -Force
    }
}

Write-Host "=== Compilacion exitosa: .\dist\Esports_EMG_Studio\Esports_EMG_Studio.exe ===" -ForegroundColor Green
