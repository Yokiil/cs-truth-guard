<#
.SYNOPSIS
  Safe local development installer for cs-truth-guard in Antigravity (v0.3.0).

.DESCRIPTION
  Safety guarantees:
  - Unlinking a Junction/Symlink removes only the pointer and never deletes files.
  - Real directories (either foreign folders or standalone Copy snapshots that may
    contain local user edits) are NEVER overwritten or deleted unless `-Force` is
    explicitly supplied. Foreign directories without a matching `plugin.json`
    (`"name": "cs-truth-guard"`) are flagged explicitly.

.EXAMPLE
  .\scripts\install-local.ps1 -Action Link
  .\scripts\install-local.ps1 -Action Copy -Force
  .\scripts\install-local.ps1 -Action EnableStrictHook
  .\scripts\install-local.ps1 -Action Uninstall
  .\scripts\install-local.ps1 -Action Status
#>

param(
    [ValidateSet("Link", "Copy", "Uninstall", "Status", "EnableStrictHook", "DisableStrictHook")]
    [string]$Action = "Status",

    [switch]$Force,

    [string]$TargetDir = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$HooksJsonPath = Join-Path $RepoRoot "hooks.json"

if ([string]::IsNullOrWhiteSpace($TargetDir)) {
    $PluginsDir = Join-Path $HOME ".gemini\config\plugins"
    $TargetDir = Join-Path $PluginsDir "cs-truth-guard"
} else {
    $PluginsDir = Split-Path -Parent $TargetDir
}

function Test-IsReparsePoint([string]$PathToCheck) {
    if (-not (Test-Path -LiteralPath $PathToCheck)) { return $false }
    $item = Get-Item -LiteralPath $PathToCheck -Force
    return [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
}

function Test-IsOwnedPluginCopy([string]$PathToCheck) {
    $manifestPath = Join-Path $PathToCheck "plugin.json"
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) { return $false }
    try {
        $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
        return ($manifest.name -eq "cs-truth-guard")
    } catch {
        return $false
    }
}

function Remove-TargetSafely([bool]$AllowForceRealDir) {
    if (-not (Test-Path -LiteralPath $TargetDir)) {
        return $false
    }

    if (Test-IsReparsePoint $TargetDir) {
        # Safe: removes junction/symlink pointer only, never touches target contents
        cmd /c rmdir "$TargetDir" | Out-Null
        if (Test-Path -LiteralPath $TargetDir) {
            throw "Failed to unlink reparse point at $TargetDir"
        }
        Write-Host "[OK] Unlinked junction: $TargetDir" -ForegroundColor Green
        return $true
    }

    $isOwned = Test-IsOwnedPluginCopy $TargetDir
    if (-not $AllowForceRealDir) {
        if (-not $isOwned) {
            Write-Error "[ABORT] Refusing to overwrite or delete foreign non-plugin path '$TargetDir' (missing plugin.json for cs-truth-guard). Pass -Force only if you are certain."
        } else {
            Write-Error "[ABORT] '$TargetDir' is a standalone directory copy (which may contain local edits). Pass -Force to overwrite or remove it."
        }
    }

    if (-not $isOwned) {
        Write-Warning "Forcibly removing non-plugin directory: $TargetDir"
    }
    Remove-Item -LiteralPath $TargetDir -Recurse -Force
    Write-Host "[OK] Removed directory: $TargetDir" -ForegroundColor Green
    return $true
}

function Set-StrictHookState([bool]$Enable) {
    $cfg = Get-Content -LiteralPath $HooksJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $cfg.'citation-and-claim-stop-gate'.enabled = $Enable
    $jsonOut = $cfg | ConvertTo-Json -Depth 6
    [System.IO.File]::WriteAllText($HooksJsonPath, $jsonOut + "`n", (New-Object System.Text.UTF8Encoding($false)))
    $stateLabel = if ($Enable) { "ENABLED" } else { "DISABLED (zero overhead)" }
    Write-Host "[OK] Stop lifecycle hard gate is now $stateLabel in $HooksJsonPath" -ForegroundColor Green
}

switch ($Action) {
    "Status" {
        if (Test-Path -LiteralPath $TargetDir) {
            $item = Get-Item -LiteralPath $TargetDir -Force
            if (Test-IsReparsePoint $TargetDir) {
                Write-Host "[ACTIVE] Installed at $TargetDir (Live Dev Junction -> $($item.Target))" -ForegroundColor Cyan
            } elseif (Test-IsOwnedPluginCopy $TargetDir) {
                Write-Host "[ACTIVE] Installed at $TargetDir (Standalone Copy)" -ForegroundColor Cyan
            } else {
                Write-Host "[WARN]   Path exists at $TargetDir but is NOT a cs-truth-guard plugin directory" -ForegroundColor Yellow
            }
        } else {
            Write-Host "[INACTIVE] Not mounted at $TargetDir" -ForegroundColor DarkGray
        }
        if (Test-Path -LiteralPath $HooksJsonPath) {
            $cfg = Get-Content -LiteralPath $HooksJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $hookOn = [bool]$cfg.'citation-and-claim-stop-gate'.enabled
            Write-Host "[HOOKS]  citation-and-claim-stop-gate.enabled = $hookOn" -ForegroundColor Gray
        }
    }
    "Link" {
        if (Test-Path -LiteralPath $TargetDir) {
            Remove-TargetSafely -AllowForceRealDir ([bool]$Force) | Out-Null
        }
        if (-not (Test-Path -LiteralPath $PluginsDir)) {
            New-Item -ItemType Directory -Path $PluginsDir -Force | Out-Null
        }
        New-Item -ItemType Junction -Path $TargetDir -Target $RepoRoot | Out-Null
        Write-Host "[OK] Linked live dev junction: $TargetDir -> $RepoRoot" -ForegroundColor Green
    }
    "Copy" {
        if (Test-Path -LiteralPath $TargetDir) {
            Remove-TargetSafely -AllowForceRealDir ([bool]$Force) | Out-Null
        }
        if (-not (Test-Path -LiteralPath $PluginsDir)) {
            New-Item -ItemType Directory -Path $PluginsDir -Force | Out-Null
        }
        New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
        foreach ($rel in @("plugin.json", "README.md", "hooks.json", "assets", "rules", "skills", "agents", "hooks")) {
            Copy-Item -Recurse -Force (Join-Path $RepoRoot $rel) (Join-Path $TargetDir $rel)
        }
        Write-Host "[OK] Copied standalone snapshot to $TargetDir" -ForegroundColor Green
    }
    "Uninstall" {
        if (-not (Test-Path -LiteralPath $TargetDir)) {
            Write-Host "[INFO] cs-truth-guard is not currently installed at $TargetDir" -ForegroundColor Yellow
        } else {
            Remove-TargetSafely -AllowForceRealDir ([bool]$Force) | Out-Null
        }
    }
    "EnableStrictHook" {
        Set-StrictHookState $true
    }
    "DisableStrictHook" {
        Set-StrictHookState $false
    }
}
