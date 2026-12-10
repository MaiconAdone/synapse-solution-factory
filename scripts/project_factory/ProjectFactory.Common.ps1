# Synapse Project Factory - Common building blocks
#
# Pure, individually testable helpers extracted from create_ai_project.ps1 so
# the project-factory decision logic stops living inside one oversized script.
# Dot-source this file to load the functions into the caller scope:
#
#   . (Join-Path $PSScriptRoot 'project_factory\ProjectFactory.Common.ps1')
#
# Resolve-ProjectUniverse is a pure function (input string -> ordered map) and
# is covered by tests/test_project_factory_universe.py.

# Universe ids, aliases and capabilities come from config/universes.json, the
# same registry the Python analyzer, harness and CI/CD read.
$SynapseUniverseRegistryPath = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) "config\universes.json"

function ConvertTo-UniverseAlias {
    param([string]$Value)
    $Decomposed = $Value.Trim().ToLowerInvariant().Normalize([System.Text.NormalizationForm]::FormD)
    $Plain = -join ($Decomposed.ToCharArray() | Where-Object { [System.Globalization.CharUnicodeInfo]::GetUnicodeCategory($_) -ne [System.Globalization.UnicodeCategory]::NonSpacingMark })
    return ($Plain -replace '[^a-z0-9]+', ' ').Trim()
}

function Resolve-ProjectUniverse {
    param([string]$Value)
    $Registry = Get-Content -LiteralPath $SynapseUniverseRegistryPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $Wanted = ConvertTo-UniverseAlias $Value
    foreach ($Universe in $Registry.universes) {
        $Aliases = @($Universe.aliases | ForEach-Object { ConvertTo-UniverseAlias $_ })
        if ($Wanted -eq $Universe.id -or $Aliases -contains $Wanted) {
            return [ordered]@{
                universe = $Universe.id
                label = $Universe.label
                project_type = $Universe.project_type
                solution_focus = $Universe.solution_focus
                ml_enabled = [bool]$Universe.capabilities.ml
                ai_enabled = [bool]$Universe.capabilities.ai
                rag_enabled = [bool]$Universe.capabilities.rag
                data_treatment_enabled = [bool]$Universe.capabilities.data_treatment
                analytics_enabled = [bool]$Universe.capabilities.analytics
                description = $Universe.description
            }
        }
    }
    $Labels = ($Registry.universes | ForEach-Object { $_.label }) -join ", "
    Write-Host "ERRO: Universo do projeto invalido: $Value" -ForegroundColor Red
    Write-Host "Use um destes universos: $Labels." -ForegroundColor Yellow
    exit 1
}

function Write-TextFile {
    param(
        [string]$Path,
        [string]$Content
    )
    $Parent = Split-Path -Parent $Path
    if (!(Test-Path $Parent)) {
        New-Item -ItemType Directory -Path $Parent -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($Path, $Content, [System.Text.UTF8Encoding]::new($false))
}

function Add-KeepFile {
    param([string]$Path)
    if (!(Test-Path $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
    $Keep = Join-Path $Path ".gitkeep"
    if (!(Test-Path $Keep)) {
        "" | Set-Content -Path $Keep -Encoding UTF8
    }
}
