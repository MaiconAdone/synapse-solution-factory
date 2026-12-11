# Synapse Project Factory - Common building blocks
#
# Pure, individually testable helpers extracted from create_ai_project.ps1 so
# the project-factory decision logic stops living inside one oversized script.
# Dot-source this file to load the functions into the caller scope:
#
#   . (Join-Path $PSScriptRoot 'project_factory\ProjectFactory.Common.ps1')
#
# Resolve-ProjectUniverse and Resolve-ProjectModules are pure functions (input
# string -> ordered map) covered by tests/test_project_factory_universe.py.

# Universe ids, aliases and capabilities come from config/universes.json, the
# same registry the Python analyzer, harness and CI/CD read.
$SynapseUniverseRegistryPath = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) "config\universes.json"

function ConvertTo-UniverseAlias {
    param([string]$Value)
    $Decomposed = $Value.Trim().ToLowerInvariant().Normalize([System.Text.NormalizationForm]::FormD)
    $Plain = -join ($Decomposed.ToCharArray() | Where-Object { [System.Globalization.CharUnicodeInfo]::GetUnicodeCategory($_) -ne [System.Globalization.UnicodeCategory]::NonSpacingMark })
    return ($Plain -replace '[^a-z0-9]+', ' ').Trim()
}

function ConvertTo-UniverseProfile {
    param($Universe, [string[]]$Modules)
    $Caps = $Universe.capabilities
    return [ordered]@{
        universe = $Universe.id
        label = $Universe.label
        project_type = $Universe.project_type
        solution_focus = $Universe.solution_focus
        modules = @($Modules)
        ml_enabled = [bool]$Caps.ml
        ai_enabled = [bool]$Caps.ai
        rag_enabled = [bool]$Caps.rag
        data_treatment_enabled = [bool]$Caps.data_treatment
        analytics_enabled = [bool]$Caps.analytics
        data_engineering_enabled = [bool]$Caps.data_engineering
        agents_enabled = [bool]$Caps.agents
        chatbot_enabled = [bool]$Caps.chatbot
        description = $Universe.description
    }
}

function Resolve-ProjectUniverse {
    param([string]$Value)
    $Registry = Get-Content -LiteralPath $SynapseUniverseRegistryPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $Wanted = ConvertTo-UniverseAlias $Value
    foreach ($Universe in $Registry.universes) {
        $Aliases = @($Universe.aliases | ForEach-Object { ConvertTo-UniverseAlias $_ })
        $Aliases += ConvertTo-UniverseAlias $Universe.project_type
        if ($Wanted -eq $Universe.id -or $Aliases -contains $Wanted) {
            return ConvertTo-UniverseProfile $Universe @($Universe.modules)
        }
    }
    $Labels = ($Registry.universes | ForEach-Object { $_.label }) -join ", "
    Write-Host "ERRO: Universo do projeto invalido: $Value" -ForegroundColor Red
    Write-Host "Use um destes universos: $Labels." -ForegroundColor Yellow
    exit 1
}

# Modules (config/universes.json "modules") compose a project: an exact preset
# match keeps the preset id; any other set becomes the "custom" universe, wired
# into the project's policies by scripts/synapse_lib/module_wiring.py.
function Resolve-ProjectModules {
    param([string]$Value)
    $Registry = Get-Content -LiteralPath $SynapseUniverseRegistryPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $Catalog = @($Registry.modules | Sort-Object { [int]$_.order })
    $Chosen = @()
    foreach ($Token in ($Value -split ',')) {
        if ([string]::IsNullOrWhiteSpace($Token)) { continue }
        $Key = ConvertTo-UniverseAlias $Token
        $Match = $Catalog | Where-Object { (ConvertTo-UniverseAlias $_.id) -eq $Key -or (ConvertTo-UniverseAlias $_.label) -eq $Key } | Select-Object -First 1
        if (!$Match) {
            Write-Host "ERRO: Modulo invalido: $($Token.Trim())" -ForegroundColor Red
            Write-Host "Use: $(($Catalog | ForEach-Object { $_.id }) -join ', ')." -ForegroundColor Yellow
            exit 1
        }
        $Chosen += $Match.id
    }
    $Ordered = @($Catalog | Where-Object { $Chosen -contains $_.id } | ForEach-Object { $_.id })
    if ($Ordered.Count -eq 0) {
        Write-Host "ERRO: escolha ao menos um modulo." -ForegroundColor Red
        exit 1
    }
    foreach ($Universe in $Registry.universes) {
        $Preset = @($Universe.modules)
        if ($Preset.Count -eq $Ordered.Count -and !(Compare-Object $Preset $Ordered)) {
            return ConvertTo-UniverseProfile $Universe $Ordered
        }
    }
    $Capabilities = [ordered]@{}
    foreach ($Name in $Registry.capabilities.PSObject.Properties.Name) { $Capabilities[$Name] = $false }
    foreach ($Name in @($Registry.base.capabilities)) { $Capabilities[$Name] = $true }
    $Labels = @()
    foreach ($Module in ($Catalog | Where-Object { $Ordered -contains $_.id })) {
        foreach ($Name in @($Module.capabilities)) { $Capabilities[$Name] = $true }
        $Labels += $Module.label
    }
    $Custom = [pscustomobject]@{
        id = "custom"
        label = "Composto: " + ($Labels -join " + ")
        project_type = "enterprise-custom-solution-system"
        solution_focus = "custom"
        capabilities = [pscustomobject]$Capabilities
        description = "Projeto composto pelos modulos escolhidos pelo cliente: " + ($Labels -join ", ") + "."
    }
    return ConvertTo-UniverseProfile $Custom $Ordered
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
