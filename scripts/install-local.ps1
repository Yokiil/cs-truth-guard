<#
.SYNOPSIS
  Local development helper to link, copy, remove, or toggle strict hooks for cs-truth-guard in Antigravity.

.EXAMPLE
  .\scripts\install-local.ps1 -Action Link
  .\scripts\install-local.ps1 -Action EnableStrictHook
  .\scripts\install-local.ps1 -Action DisableStrictHook
  .\scripts\install-local.ps1 -Action Uninstall
  .\scripts\install-local.ps1 -Action Status
#>

param(
    [ValidateSet("Link", "Copy", "Uninstall", "Status", "EnableStrictHook", "DisableStrictHook")]
    [string]$Action = "Status"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$HooksJsonPath = Join-Path $RepoRoot "hooks.json"
$PluginsDir = Join-Path $HOME ".gemini\config\plugins"
$TargetDir = Join-Path $PluginsDir "cs-truth-guard"

function Remove-TargetSafely {
    if (Test-Path $TargetDir) {
        $item = Get-Item $TargetDir -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            cmd /c rmdir "$TargetDir" | Out-Null
            Write-Host "[OK] Unlinked junction: $TargetDir" -ForegroundColor Green
        } else {
            Remove-Item -Recurse -Force $TargetDir
            Write-Host "[OK] Removed copied plugin directory: $TargetDir" -ForegroundColor Green
        }
    } else {
        Write-Host "[INFO] cs-truth-guard is not currently installed at $TargetDir" -ForegroundColor Yellow
    }
}

function Set-StrictHookState([bool]$Enable) {
    $cfg = Get-Content $HooksJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $cfg.'citation-and-claim-stop-gate'.enabled = $Enable
    $jsonOut = $cfg | ConvertTo-Json -Depth 6
    [System.IO.File]::WriteAllText($HooksJsonPath, $jsonOut + "`n", (New-Object System.Text.UTF8Encoding($false)))
    $stateLabel = if ($Enable) { "ENABLED" } else { "DISABLED (zero overhead)" }
    Write-Host "[OK] Stop lifecycle hard gate is now $stateLabel in $HooksJsonPath" -ForegroundColor Green
}

switch ($Action) {
    "Status" {
        if (Test-Path $TargetDir) {
            $item = Get-Item $TargetDir -Force
            $isJunction = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
            $mode = if ($isJunction) { "Live Dev Junction -> $($item.Target)" } else { "Standalone Copy" }
            Write-Host "[ACTIVE] Installed at $TargetDir ($mode)" -ForegroundColor Cyan
        } else {
            Write-Host "[INACTIVE] Not mounted in global Antigravity plugins ($TargetDir)" -ForegroundColor DarkGray
        }
        if (Test-Path $HooksJsonPath) {
            $cfg = Get-Content $HooksJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $hookOn = [bool]$cfg.'citation-and-claim-stop-gate'.enabled
            Write-Host "[HOOKS]  citation-and-claim-stop-gate.enabled = $hookOn" -ForegroundColor Gray
        }
    }
    "Link" {
        if (-not (Test-Path $PluginsDir)) {
            New-Item -ItemType Directory -Path $PluginsDir -Force | Out-Null
        }
        if (Test-Path $TargetDir) {
            Remove-TargetSafely
        }
        New-Item -ItemType Junction -Path $TargetDir -Target $RepoRoot | Out-Null
        Write-Host "[OK] Linked live dev junction: $TargetDir -> $RepoRoot" -ForegroundColor Green
        Write-Host "     Edits in this repo now take effect immediately on the next agent turn."
    }
    "Copy" {
        if (-not (Test-Path $PluginsDir)) {
            New-Item -ItemType Directory -Path $PluginsDir -Force | Out-Null
        }
        if (Test-Path $TargetDir) {
            Remove-TargetSafely
        }
        New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
        foreach ($rel in @("plugin.json", "README.md", "hooks.json", "assets", "rules", "skills", "agents", "hooks")) {
            Copy-Item -Recurse -Force (Join-Path $RepoRoot $rel) (Join-Path $TargetDir $rel)
        }
        Write-Host "[OK] Copied standalone snapshot to $TargetDir" -ForegroundColor Green
    }
    "Uninstall" {
        Remove-TargetSafely
    }
    "EnableStrictHook" {
        Set-StrictHookState $true
    }
    "DisableStrictHook" {
        Set-StrictHookState $false
    }
}
