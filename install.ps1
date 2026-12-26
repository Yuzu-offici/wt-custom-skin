<#
.SYNOPSIS
  Install wt-custom-skin as a global Antigravity plugin (~/.gemini/config/plugins/wt-custom-skin).
.EXAMPLE
  .\install.ps1
  .\install.ps1 -TargetDir "$env:USERPROFILE\.gemini\config\plugins\wt-custom-skin"
#>
param(
  [string]$TargetDir = (Join-Path $env:USERPROFILE ".gemini\config\plugins\wt-custom-skin"),
  [switch]$RemoveLooseSkill
)

$ErrorActionPreference = "Stop"
$SourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path

New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

$Items = @("plugin.json", "README.md", "LICENSE", "NOTICE", "config.example.json", "docs", "assets", "rules", "skills")
foreach ($item in $Items) {
  $src = Join-Path $SourceDir $item
  $dst = Join-Path $TargetDir $item
  if (Test-Path $dst) { Remove-Item -Recurse -Force $dst }
  Copy-Item -Recurse -Force $src $dst
}

if ($RemoveLooseSkill) {
  $loose = Join-Path $env:USERPROFILE ".gemini\config\skills\wt-custom-skin"
  if (Test-Path $loose) {
    Remove-Item -Recurse -Force $loose
    Write-Host "Removed loose skill: $loose"
  }
}

Write-Host "Installed wt-custom-skin plugin to: $TargetDir"
Write-Host "Next step: run environment doctor:"
Write-Host "  python `"$TargetDir\skills\wt-custom-skin\scripts\wt_env.py`" --doctor"
