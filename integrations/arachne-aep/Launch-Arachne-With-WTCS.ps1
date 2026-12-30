<#
.SYNOPSIS
  Launch Arachne Workbench with ARACHNE_PLUGIN_PYTHON and WT_CUSTOM_SKIN_SCRIPTS
  automatically resolved via wt_env.py (and clearing ELECTRON_RUN_AS_NODE).
.EXAMPLE
  .\Launch-Arachne-With-WTCS.ps1
  .\Launch-Arachne-With-WTCS.ps1 -ArachneDir "D:\Arachne\Arachne 阿拉克涅-0.4.0-windows-x64"
#>
param(
  [string]$ArachneDir = "",
  [string]$PythonExe = "",
  [string]$DataDir = ""
)

$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$ScriptsDir = Resolve-Path (Join-Path $Here "..\..\skills\wt-custom-skin\scripts")

# 1. Resolve Python interpreter (prefer Blender bundled Python with numpy/cv2/PIL)
if (-not $PythonExe) {
  $pyCand = Get-Command python -ErrorAction SilentlyContinue
  if ($pyCand) {
    $envJson = & $pyCand.Source (Join-Path $ScriptsDir "wt_env.py") 2>$null | ConvertFrom-Json
    if ($envJson -and $envJson.blender_python -and (Test-Path $envJson.blender_python)) {
      $PythonExe = $envJson.blender_python
    } else {
      $PythonExe = $pyCand.Source
    }
  }
}
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
  throw "Python executable not found. Pass -PythonExe <path_to_python.exe>."
}

# 2. Resolve Arachne installation directory
if (-not $ArachneDir) {
  $rootsJson = Join-Path $env:LOCALAPPDATA "Arachne\Workbench\install-roots.json"
  if (Test-Path $rootsJson) {
    try {
      $rj = Get-Content $rootsJson -Raw -Encoding UTF8 | ConvertFrom-Json
      foreach ($item in $rj) {
        if ($item -is [string] -and (Test-Path (Join-Path $item "Arachne.exe"))) { $ArachneDir = $item; break }
      }
    } catch {}
  }
  if (-not $ArachneDir) {
    $cli = Get-Command arachne -ErrorAction SilentlyContinue
    if ($cli) {
      $cand = Split-Path -Parent (Split-Path -Parent $cli.Source)
      if (Test-Path (Join-Path $cand "Arachne.exe")) { $ArachneDir = $cand }
    }
  }
}
if (-not $ArachneDir -or -not (Test-Path (Join-Path $ArachneDir "Arachne.exe"))) {
  throw "Arachne.exe not found. Pass -ArachneDir <Arachne_install_dir>."
}

# 3. Clear ELECTRON_RUN_AS_NODE and inject plugin bridge environment
Remove-Item Env:ELECTRON_RUN_AS_NODE -ErrorAction SilentlyContinue
$env:ARACHNE_PLUGIN_PYTHON = $PythonExe
$env:WT_CUSTOM_SKIN_SCRIPTS = $ScriptsDir.Path
if ($DataDir) { $env:ARACHNE_DATA_DIR = $DataDir }

Write-Host "ARACHNE_PLUGIN_PYTHON  = $env:ARACHNE_PLUGIN_PYTHON"
Write-Host "WT_CUSTOM_SKIN_SCRIPTS = $env:WT_CUSTOM_SKIN_SCRIPTS"
Start-Process -FilePath (Join-Path $ArachneDir "Arachne.exe") -WorkingDirectory $ArachneDir
