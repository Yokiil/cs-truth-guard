<#
.SYNOPSIS
    Safe DeepSeek Harness (DSH) plugin installer & profile linker for cs-truth-guard (v0.10.0).
.DESCRIPTION
    Links or copies cs-truth-guard into `$HOME\.dsh\plugins\cs-truth-guard` and registers
    the bundle in DSH profiles (`desktop`, `web`, or custom profiles containing `package.json`),
    with non-destructive rollback on uninstall.
#>
[CmdletBinding()]
param(
    [ValidateSet('Status', 'Link', 'Uninstall')]
    [string]$Action = 'Status',
    [string]$DshRoot = (Join-Path $env:USERPROFILE '.dsh'),
    [string[]]$Profiles = @()
)

$ErrorActionPreference = 'Stop'
$pluginId = 'cs-truth-guard'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pluginsDir = Join-Path $DshRoot 'plugins'
$pluginTarget = Join-Path $pluginsDir $pluginId
$profilesRoot = Join-Path $DshRoot 'profiles'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function New-DirectoryLink {
    param([string]$LinkPath, [string]$TargetPath)
    $parent = Split-Path -Parent $LinkPath
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    try {
        New-Item -ItemType SymbolicLink -Path $LinkPath -Target $TargetPath -ErrorAction Stop | Out-Null
    } catch {
        New-Item -ItemType Junction -Path $LinkPath -Target $TargetPath -ErrorAction Stop | Out-Null
    }
}

function Remove-SafeLink {
    param([string]$PathToRemove)
    if (-not (Test-Path -LiteralPath $PathToRemove)) { return }
    $item = Get-Item -LiteralPath $PathToRemove -Force
    if (-not ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Refusing to delete non-link real directory: $PathToRemove"
    }
    $item.Delete()
}

function Get-TargetProfileDirs {
    if (-not (Test-Path -LiteralPath $profilesRoot -PathType Container)) { return @() }
    $all = @(Get-ChildItem -LiteralPath $profilesRoot -Directory -Force | Where-Object {
        Test-Path -LiteralPath (Join-Path $_.FullName 'package.json') -PathType Leaf
    })
    if ($Profiles.Count -gt 0) {
        return @($all | Where-Object { $_.Name -in $Profiles })
    }
    return $all
}

if ($Action -eq 'Status') {
    Write-Host "=== cs-truth-guard DSH Status ===" -ForegroundColor Cyan
    Write-Host "DSH Root     : $DshRoot"
    $pluginExists = Test-Path -LiteralPath $pluginTarget
    Write-Host "Plugin Mount : $pluginTarget (exists=$pluginExists)"
    foreach ($prof in (Get-TargetProfileDirs)) {
        $pkg = Get-Content -LiteralPath (Join-Path $prof.FullName 'package.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $bundles = @()
        if ($pkg.dsh -and $pkg.dsh.profile -and $pkg.dsh.profile.bundles) {
            $bundles = @($pkg.dsh.profile.bundles)
        }
        $inBundle = $pluginId -in $bundles
        $nmLink = Test-Path -LiteralPath (Join-Path $prof.FullName "node_modules\$pluginId")
        Write-Host ("Profile [{0}] : in_bundles={1}, node_modules_linked={2}" -f $prof.Name, $inBundle, $nmLink)
    }
    exit 0
}

if ($Action -eq 'Link') {
    if (-not (Test-Path -LiteralPath $DshRoot -PathType Container)) {
        throw "DSH home directory not found: $DshRoot"
    }
    New-Item -ItemType Directory -Path $pluginsDir -Force | Out-Null
    if (Test-Path -LiteralPath $pluginTarget) {
        Remove-SafeLink $pluginTarget
    }
    New-DirectoryLink -LinkPath $pluginTarget -TargetPath $repoRoot

    # Refresh local env snapshot card on install
    $snapshotScript = Join-Path $repoRoot 'skills\cs-deep-verify\scripts\env_snapshot.py'
    if ((Get-Command python -ErrorAction SilentlyContinue) -and (Test-Path -LiteralPath $snapshotScript)) {
        & python $snapshotScript --write | Out-Null
    }

    $targetProfiles = Get-TargetProfileDirs
    foreach ($prof in $targetProfiles) {
        $pkgPath = Join-Path $prof.FullName 'package.json'
        $pkg = Get-Content -LiteralPath $pkgPath -Raw -Encoding UTF8 | ConvertFrom-Json

        if (-not $pkg.dependencies) {
            $pkg | Add-Member -NotePropertyName dependencies -NotePropertyValue ([pscustomobject]@{}) -Force
        }
        $normalizedTarget = $pluginTarget.Replace('\', '/')
        $pkg.dependencies | Add-Member -NotePropertyName $pluginId -NotePropertyValue "link:$normalizedTarget" -Force

        if (-not $pkg.dsh) {
            $pkg | Add-Member -NotePropertyName dsh -NotePropertyValue ([pscustomobject]@{ profile = [pscustomobject]@{ bundles = @() } }) -Force
        }
        if (-not $pkg.dsh.profile) {
            $pkg.dsh | Add-Member -NotePropertyName profile -NotePropertyValue ([pscustomobject]@{ bundles = @() }) -Force
        }
        $existingBundles = @()
        if ($null -ne $pkg.dsh.profile.bundles) {
            $existingBundles = @($pkg.dsh.profile.bundles | Where-Object { $_ -ne $pluginId })
        }
        $headlessIdx = [Array]::IndexOf($existingBundles, '@deepseek-ai/dsh-headless')
        if ($headlessIdx -ge 0) {
            $before = if ($headlessIdx -gt 0) { $existingBundles[0..($headlessIdx - 1)] } else { @() }
            $after = $existingBundles[$headlessIdx..($existingBundles.Count - 1)]
            $pkg.dsh.profile.bundles = @($before) + @($pluginId) + @($after)
        } else {
            $pkg.dsh.profile.bundles = @($existingBundles) + @($pluginId)
        }

        $jsonOut = ($pkg | ConvertTo-Json -Depth 50) + "`n"
        [IO.File]::WriteAllText($pkgPath, $jsonOut, $utf8NoBom)

        $nmPluginPath = Join-Path $prof.FullName "node_modules\$pluginId"
        if (Test-Path -LiteralPath $nmPluginPath) {
            Remove-SafeLink $nmPluginPath
        }
        New-DirectoryLink -LinkPath $nmPluginPath -TargetPath $pluginTarget
        Write-Host "[OK] Linked $pluginId into DSH profile '$($prof.Name)'" -ForegroundColor Green
    }
    Write-Host "[DONE] cs-truth-guard mounted into DSH. Restart DeepSeek Harness Desktop to reload desktop bundles." -ForegroundColor Cyan
    exit 0
}

if ($Action -eq 'Uninstall') {
    foreach ($prof in (Get-TargetProfileDirs)) {
        $pkgPath = Join-Path $prof.FullName 'package.json'
        $pkg = Get-Content -LiteralPath $pkgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($pkg.dependencies -and $pkg.dependencies.PSObject.Properties[$pluginId]) {
            $pkg.dependencies.PSObject.Properties.Remove($pluginId)
        }
        if ($pkg.dsh -and $pkg.dsh.profile -and $null -ne $pkg.dsh.profile.bundles) {
            $pkg.dsh.profile.bundles = @(@($pkg.dsh.profile.bundles) | Where-Object { $_ -ne $pluginId })
        }
        $jsonOut = ($pkg | ConvertTo-Json -Depth 50) + "`n"
        [IO.File]::WriteAllText($pkgPath, $jsonOut, $utf8NoBom)

        $nmPluginPath = Join-Path $prof.FullName "node_modules\$pluginId"
        if (Test-Path -LiteralPath $nmPluginPath) {
            Remove-SafeLink $nmPluginPath
        }
        Write-Host "[OK] Unlinked $pluginId from DSH profile '$($prof.Name)'" -ForegroundColor Yellow
    }
    if (Test-Path -LiteralPath $pluginTarget) {
        Remove-SafeLink $pluginTarget
    }
    Write-Host "[DONE] Uninstalled cs-truth-guard from DSH." -ForegroundColor Cyan
    exit 0
}
