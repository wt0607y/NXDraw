<#
.SYNOPSIS
    Installs the nx-iso-drafting skill from NXDraw into an AI Agent skills directory.
.EXAMPLE
    .\install.ps1
    .\install.ps1 -TargetDir "$env:USERPROFILE\.gemini\config\skills"
    .\install.ps1 -TargetDir "D:\MyProject\.agents\skills"
#>
[CmdletBinding()]
param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE '.gemini\config\skills')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$SourceSkill = Join-Path $RepoRoot 'skills\nx-iso-drafting'
if (-not (Test-Path -LiteralPath (Join-Path $SourceSkill 'SKILL.md'))) {
    throw "Source skill not found at: $SourceSkill"
}

$DestSkill = Join-Path $TargetDir 'nx-iso-drafting'
New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null

if (Test-Path -LiteralPath $DestSkill) {
    Remove-Item -LiteralPath $DestSkill -Recurse -Force
}

Copy-Item -LiteralPath $SourceSkill -Destination $DestSkill -Recurse -Force
Write-Output ("Installed nx-iso-drafting skill to: " + $DestSkill)
Write-Output "Run environment probe:"
Write-Output ("  powershell -NoProfile -ExecutionPolicy Bypass -File `"{0}\scripts\resolve_nx_env.ps1`" -Action Probe" -f $DestSkill)
