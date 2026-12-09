<#
.SYNOPSIS
  Local development helper to link, copy, or remove cs-truth-guard in Antigravity.

.DESCRIPTION
  - Link (Recommended for tuning): Creates a Windows Directory Junction at
    ~/.gemini/config/plugins/cs-truth-guard pointing directly to this Git repo,
    so edits to rules/AGENTS.md or skills/cs-deep-verify/SKILL.md take effect live.
  - Copy: Copies a standalone snapshot into ~/.gemini/config/plugins/cs-truth-guard.
  - Uninstall: Removes ~/.gemini/config/plugins/cs-truth-guard safely without
    deleting any files in this Git repository.
  - Status: Checks whether cs-truth-guard is currently mounted globally.

.EXAMPLE
  .\scripts\install-local.ps1 -Action Link
  .\scripts\install-local.ps1 -Action Uninstall
  .\scripts\install-local.ps1 -Action Status
#>

param(
    [ValidateSet("Link", "Copy", "Uninstall", "Status")]
    [string]$Action = "Status"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PluginsDir = Join-Path $HOME ".gemini\config\plugins"
$TargetDir = Join-Path $PluginsDir "cs-truth-guard"

function Remove-TargetSafely {
    if (Test-Path $TargetDir) {
        $item = Get-Item $TargetDir -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            # Remove junction pointer only, never delete target repo contents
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
        foreach ($rel in @("plugin.json", "README.md", "assets", "rules", "skills")) {
            Copy-Item -Recurse -Force (Join-Path $RepoRoot $rel) (Join-Path $TargetDir $rel)
        }
        Write-Host "[OK] Copied standalone snapshot to $TargetDir" -ForegroundColor Green
    }
    "Uninstall" {
        Remove-TargetSafely
    }
}
