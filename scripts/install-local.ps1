<#
.SYNOPSIS
  Safe local development installer for cs-truth-guard in Antigravity (v0.10.0).

.EXAMPLE
  .\scripts\install-local.ps1 -Action Link
  .\scripts\install-local.ps1 -Action RefreshSnapshot
  .\scripts\install-local.ps1 -Action Copy -Force
  .\scripts\install-local.ps1 -Action EnableStrictHook
  .\scripts\install-local.ps1 -Action Uninstall
  .\scripts\install-local.ps1 -Action Status
#>

param(
    [ValidateSet("Link", "Copy", "Uninstall", "Status", "RefreshSnapshot", "EnableStrictHook", "DisableStrictHook")]
    [string]$Action = "Status",

    [switch]$Force,

    [string]$TargetDir = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$HooksJsonPath = Join-Path $RepoRoot "hooks.json"
$SnapshotScript = Join-Path $RepoRoot "skills\cs-deep-verify\scripts\env_snapshot.py"
$SnapshotFile = Join-Path $RepoRoot ".local_env_snapshot.md"

if ([string]::IsNullOrWhiteSpace($TargetDir)) {
    $PluginsDir = Join-Path $HOME ".gemini\config\plugins"
    $TargetDir = Join-Path $PluginsDir "cs-truth-guard"
} else {
    $PluginsDir = Split-Path -Parent $TargetDir
}

function Update-EnvSnapshot([string]$OutFile) {
    if (Get-Command python -ErrorAction SilentlyContinue) {
        python $SnapshotScript --out $OutFile | Out-Null
        Write-Host "[OK] Refreshed local environment fast-path snapshot: $OutFile" -ForegroundColor Green
    }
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
        [System.IO.Directory]::Delete($TargetDir, $false)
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
        $snapStatus = if (Test-Path -LiteralPath $SnapshotFile) { "Present ($SnapshotFile)" } else { "Not generated yet (run -Action RefreshSnapshot)" }
        Write-Host "[SNAP]   Local env snapshot: $snapStatus" -ForegroundColor Gray
    }
    "RefreshSnapshot" {
        Update-EnvSnapshot $SnapshotFile
    }
    "Link" {
        if (Test-Path -LiteralPath $TargetDir) {
            Remove-TargetSafely -AllowForceRealDir ([bool]$Force) | Out-Null
        }
        if (-not (Test-Path -LiteralPath $PluginsDir)) {
            New-Item -ItemType Directory -Path $PluginsDir -Force | Out-Null
        }
        Update-EnvSnapshot $SnapshotFile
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
        Update-EnvSnapshot (Join-Path $TargetDir ".local_env_snapshot.md")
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
