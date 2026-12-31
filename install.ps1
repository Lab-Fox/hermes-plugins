# Installs (or updates) the plugins in this repository into a Hermes home folder. Windows / PowerShell.
#
#   .\install.ps1                                  # all plugins
#   .\install.ps1 -Only accounts,desktop-extras    # some of them
#   .\install.ps1 -HermesHome D:\hermes            # a Hermes home somewhere else
#
# What it does, and nothing else:
#   1. Finds the Hermes home: -HermesHome, else $env:HERMES_HOME, else %LOCALAPPDATA%\hermes.
#   2. Moves plugin folders it replaces, and the old v1 plugins that 2.0 replaced (provider-keys,
#      nanogpt-accounts, opencode-accounts, nanogpt-image, session-context, word-suggest and their
#      model-provider halves), into <home>\backups\hermes-plugins-<time>\. Nothing is deleted.
#   3. Copies the chosen plugins into <home>\plugins (Accounts also into plugins\model-providers).
# It never touches .env, config.yaml, plugin-data (your keys and settings) or any other plugin.
# Enabling the plugins is a separate step (see the README).
param(
    [string]$HermesHome = '',
    [string[]]$Only = @()
)
$ErrorActionPreference = 'Stop'

# plugin id -> folders it installs (relative to plugins\)
$Plugins = [ordered]@{
    'accounts'       = @('accounts', 'model-providers\accounts')
    'desktop-extras' = @('desktop-extras')
    'netcrawler'     = @('netcrawler')
    'resourceful'    = @('resourceful')
    'publish-guard'  = @('publish-guard')
}
# v1 folders replaced by 2.0. Left in place they would register the same providers twice.
$Replaced = @(
    'plugins\provider-keys', 'plugins\nanogpt-accounts', 'plugins\opencode-accounts', 'plugins\nanogpt-image',
    'plugins\session-context', 'plugins\word-suggest',
    'plugins\model-providers\free-providers', 'plugins\model-providers\nanogpt', 'plugins\model-providers\opencode-accounts',
    'desktop-plugins\provider-keys', 'desktop-plugins\session-context', 'desktop-plugins\word-suggest'
)

if (-not $HermesHome) { $HermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:LOCALAPPDATA 'hermes' } }
if (-not (Test-Path (Join-Path $HermesHome 'config.yaml'))) {
    throw "No Hermes home at $HermesHome (no config.yaml there). Run Hermes once, or pass -HermesHome <folder>."
}

$chosen = if ($Only.Count) { $Only | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ } } else { @($Plugins.Keys) }
foreach ($id in $chosen) { if (-not $Plugins.Contains($id)) { throw "Unknown plugin '$id'. Choose from: $($Plugins.Keys -join ', ')" } }

$backup = Join-Path $HermesHome ("backups\hermes-plugins-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
function Move-ToBackup([string]$rel) {
    $path = Join-Path $HermesHome $rel
    if (-not (Test-Path $path)) { return }
    $dest = Join-Path $backup $rel
    New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
    Move-Item -Path $path -Destination $dest
    Write-Host "  moved aside: $rel"
}

Write-Host "Hermes home: $HermesHome"
if ($chosen -contains 'accounts' -or $chosen -contains 'desktop-extras') {
    foreach ($rel in $Replaced) { Move-ToBackup $rel }
}
foreach ($id in $chosen) {
    foreach ($folder in $Plugins[$id]) {
        $source = Join-Path $PSScriptRoot "plugins\$folder"
        if (-not (Test-Path (Join-Path $source 'plugin.yaml'))) { throw "Missing $source - run this from a full clone of the repository." }
        Move-ToBackup "plugins\$folder"
        $target = Join-Path $HermesHome "plugins\$folder"
        New-Item -ItemType Directory -Force (Split-Path $target) | Out-Null
        Copy-Item -Path $source -Destination $target -Recurse
        Get-ChildItem $target -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
        Write-Host "  installed: plugins\$folder"

        # Keep existing copies in extra Hermes profiles (profiles\<name>\plugins\) in sync too.
        $profilesDir = Join-Path $HermesHome 'profiles'
        if (Test-Path $profilesDir) {
            foreach ($prof in (Get-ChildItem $profilesDir -Directory -ErrorAction SilentlyContinue)) {
                $profTarget = Join-Path $prof.FullName "plugins\$folder"
                if (Test-Path $profTarget) {
                    Move-ToBackup "profiles\$($prof.Name)\plugins\$folder"
                    New-Item -ItemType Directory -Force (Split-Path $profTarget) | Out-Null
                    Copy-Item -Path $source -Destination $profTarget -Recurse
                    Get-ChildItem $profTarget -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
                    Write-Host "  updated:   profiles\$($prof.Name)\plugins\$folder"
                }
            }
        }
    }
}
if (Test-Path $backup) { Write-Host "Earlier copies are in $backup" }

Write-Host ''
Write-Host 'Next (see README, "Instructions for AI agents"):'
foreach ($id in $chosen) { Write-Host "  hermes plugins enable $id" }
if ($chosen -contains 'netcrawler') { Write-Host '  hermes pm repair            # installs NetCrawler''s Python packages' }
Write-Host '  hermes gateway restart'
Write-Host 'Then restart Hermes Desktop and switch on the Desktop parts of Accounts and Desktop Extras'
Write-Host 'under Capabilities -> Plugins.'
