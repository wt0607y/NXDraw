<#
.SYNOPSIS
    Multi-version Siemens NX (NX 12 ~ NX 2606+) & 58图纸 A3 Template Resolver and Batch Runner.
.DESCRIPTION
    Discovers installed NX versions, resolves 58A3-noviews-template.prt / 58A3-noviews-asm-template.prt
    under <NX_ROOT>\ZNX_Template\NX_Template File\ (parsing 58ugs_drawing_templates_simpl_chinese.pax),
    and executes Stage 1/2/3/4 Python scripts via standalone Python or NX run_journal.exe.
#>
[CmdletBinding()]
param(
    [ValidateSet('Probe', 'Extract', 'Layout', 'Validate', 'Build')]
    [string]$Action = 'Probe',

    [string]$NxVersion = '',

    [ValidateSet('Part', 'Assembly')]
    [string]$DrawingKind = 'Part',

    [string]$JobJson = '',

    [string]$WorkDir = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SkillRoot = Split-Path -Parent $ScriptDir
$ProfilePath = Join-Path $SkillRoot 'config\drafting_profile.json'

function Get-InstalledNxRoots {
    $found = New-Object System.Collections.Generic.List[string]

    if ($env:UGII_BASE_DIR -and (Test-Path -LiteralPath $env:UGII_BASE_DIR -ErrorAction SilentlyContinue)) {
        $found.Add($env:UGII_BASE_DIR.TrimEnd('\'))
    }

    $searchParents = @(
        'C:\Program Files\Siemens',
        'D:\Program Files\Siemens',
        'E:\Program Files\Siemens',
        'C:\Siemens',
        'D:\Siemens'
    )
    foreach ($parent in $searchParents) {
        if (Test-Path -LiteralPath $parent -ErrorAction SilentlyContinue) {
            Get-ChildItem -LiteralPath $parent -Directory -ErrorAction SilentlyContinue | ForEach-Object {
                $runner = Join-Path $_.FullName 'NXBIN\run_journal.exe'
                if (Test-Path -LiteralPath $runner -ErrorAction SilentlyContinue) {
                    $p = $_.FullName.TrimEnd('\')
                    if (-not $found.Contains($p)) {
                        $found.Add($p)
                    }
                }
            }
        }
    }

    $regRoots = @(
        'HKLM:\SOFTWARE\Unigraphics Solutions',
        'HKLM:\SOFTWARE\Siemens\NX'
    )
    foreach ($reg in $regRoots) {
        if (Test-Path $reg -ErrorAction SilentlyContinue) {
            Get-ChildItem -Path $reg -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
                $props = Get-ItemProperty -Path $_.PSPath -ErrorAction SilentlyContinue
                foreach ($propName in @('UGII_BASE_DIR', 'InstallDir', 'BaseDir')) {
                    if ($props -and ($props.PSObject.Properties.Name -contains $propName)) {
                        $val = [string]$props.$propName
                        if ($val -and (Test-Path -LiteralPath (Join-Path $val 'NXBIN\run_journal.exe') -ErrorAction SilentlyContinue)) {
                            $p = $val.TrimEnd('\')
                            if (-not $found.Contains($p)) {
                                $found.Add($p)
                            }
                        }
                    }
                }
            }
        }
    }
    return $found
}

function Resolve-TargetNxRoot {
    param(
        [System.Collections.Generic.List[string]]$Roots,
        [string]$RequestedVersion
    )
    if ($Roots.Count -eq 0) {
        throw 'No Siemens NX installation with NXBIN\run_journal.exe was found on this machine.'
    }
    if ($RequestedVersion) {
        foreach ($r in $Roots) {
            if ((Split-Path -Leaf $r) -match [regex]::Escape($RequestedVersion)) {
                return $r
            }
        }
        throw ("Requested NX version '{0}' not found. Installed roots: {1}" -f $RequestedVersion, ($Roots -join ', '))
    }
    if ($env:UGII_BASE_DIR) {
        $envNorm = $env:UGII_BASE_DIR.TrimEnd('\')
        if ($Roots.Contains($envNorm)) {
            return $envNorm
        }
    }
    foreach ($pref in @('2606', '2512', '2412', '2406', '2312', '2306', '2212', '12.0')) {
        foreach ($r in $Roots) {
            if ((Split-Path -Leaf $r) -match [regex]::Escape($pref)) {
                return $r
            }
        }
    }
    return $Roots[0]
}

function Resolve-A3Template {
    param(
        [string]$NxRoot,
        [string]$Kind
    )
    $tplDir = Join-Path $NxRoot 'ZNX_Template\NX_Template File'
    $paxPath = Join-Path $tplDir '58ugs_drawing_templates_simpl_chinese.pax'
    $targetDisplayName = if ($Kind -eq 'Assembly') { 'A3 - 装配 58' } else { 'A3 - 58' }
    $fallbackFile = if ($Kind -eq 'Assembly') { '58A3-noviews-asm-template.prt' } else { '58A3-noviews-template.prt' }

    $resolvedFile = $null
    if (Test-Path -LiteralPath $paxPath -ErrorAction SilentlyContinue) {
        try {
            [xml]$xmlDoc = Get-Content -LiteralPath $paxPath -Encoding UTF8 -Raw
            $ns = New-Object System.Xml.XmlNamespaceManager($xmlDoc.NameTable)
            $ns.AddNamespace('p', 'http://www.ugsolutions.com/Schemas/2001/UGPalettes')
            $entries = $xmlDoc.SelectNodes('//p:PaletteEntry', $ns)
            foreach ($entry in $entries) {
                $pres = $entry.SelectSingleNode('p:Presentation', $ns)
                if ($pres -and $pres.GetAttribute('name') -eq $targetDisplayName) {
                    $fnNode = $entry.SelectSingleNode('p:ObjectData/p:Filename', $ns)
                    if ($fnNode -and $fnNode.InnerText) {
                        $resolvedFile = Join-Path $tplDir $fnNode.InnerText.Trim()
                        break
                    }
                }
            }
        } catch {
            $resolvedFile = $null
        }
    }

    if (-not $resolvedFile) {
        $resolvedFile = Join-Path $tplDir $fallbackFile
    }

    return @{
        template_dir = $tplDir
        pax_path = $paxPath
        template_name = $targetDisplayName
        template_file = $resolvedFile
        template_exists = [bool](Test-Path -LiteralPath $resolvedFile -ErrorAction SilentlyContinue)
    }
}

function Find-StandalonePython {
    foreach ($cmdName in @('python', 'python3', 'py')) {
        $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -and ($cmd.Source -notmatch 'WindowsApps')) {
            return $cmd.Source
        }
    }
    $extraCandidates = @(
        'C:\Python311\python.exe',
        'C:\Python310\python.exe',
        'C:\Python39\python.exe',
        'C:\Python38\python.exe',
        'C:\Python37\python.exe',
        'C:\Python36\python.exe'
    )
    foreach ($c in $extraCandidates) {
        if (Test-Path -LiteralPath $c -ErrorAction SilentlyContinue) { return $c }
    }
    return $null
}

function Invoke-NxJournal {
    param(
        [string]$NxRoot,
        [string]$ScriptPath,
        [string]$JobJsonPath,
        [string]$RunWorkDir
    )
    $runner = Join-Path $NxRoot 'NXBIN\run_journal.exe'
    if (-not (Test-Path -LiteralPath $runner)) {
        throw "NX run_journal.exe not found at: $runner"
    }
    if (-not (Test-Path -LiteralPath $ScriptPath)) {
        throw "Journal script not found at: $ScriptPath"
    }
    $effectiveWork = if ($RunWorkDir) { $RunWorkDir } else { Join-Path $env:TEMP 'nx_iso_drafting_work' }
    $nxTmp = Join-Path $effectiveWork 'nx_batch_logs'
    New-Item -ItemType Directory -Path $nxTmp -Force | Out-Null
    $consoleLog = Join-Path $effectiveWork ("{0}_console.log" -f [System.IO.Path]::GetFileNameWithoutExtension($ScriptPath))

    $oldTmp = $env:UGII_TMP_DIR
    $oldBg = $env:UGII_BACKGROUND_URL
    $oldJob = $env:NX_DRAFTING_JOB_JSON
    $oldBase = $env:UGII_BASE_DIR

    try {
        $env:UGII_BASE_DIR = $NxRoot
        $env:UGII_TMP_DIR = $nxTmp
        $env:UGII_BACKGROUND_URL = 'none'
        if ($JobJsonPath) {
            $env:NX_DRAFTING_JOB_JSON = (Resolve-Path -LiteralPath $JobJsonPath).Path
        }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $runner $ScriptPath *> $consoleLog
            $exitCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
    } finally {
        $env:UGII_TMP_DIR = $oldTmp
        $env:UGII_BACKGROUND_URL = $oldBg
        $env:NX_DRAFTING_JOB_JSON = $oldJob
        $env:UGII_BASE_DIR = $oldBase
    }

    return @{
        exit_code = $exitCode
        console_log = $consoleLog
        nx_tmp_dir = $nxTmp
    }
}

$installedRoots = Get-InstalledNxRoots
$selectedRoot = Resolve-TargetNxRoot -Roots $installedRoots -RequestedVersion $NxVersion
$partTpl = Resolve-A3Template -NxRoot $selectedRoot -Kind 'Part'
$asmTpl = Resolve-A3Template -NxRoot $selectedRoot -Kind 'Assembly'
$selectedTpl = if ($DrawingKind -eq 'Assembly') { $asmTpl } else { $partTpl }
$standalonePy = Find-StandalonePython

if ($Action -eq 'Probe') {
    $result = @{
        skill_root = $SkillRoot
        profile_path = $ProfilePath
        installed_nx_roots = @($installedRoots)
        selected_nx_root = $selectedRoot
        selected_nx_name = (Split-Path -Leaf $selectedRoot)
        run_journal = (Join-Path $selectedRoot 'NXBIN\run_journal.exe')
        standalone_python = $standalonePy
        part_a3_template = $partTpl
        assembly_a3_template = $asmTpl
    }
    $result | ConvertTo-Json -Depth 6
    exit 0
}

$scriptMap = @{
    'Extract'  = (Join-Path $ScriptDir 'nx_extract_context.py')
    'Layout'   = (Join-Path $ScriptDir 'layout_and_scale.py')
    'Validate' = (Join-Path $ScriptDir 'validate_plan.py')
    'Build'    = (Join-Path $ScriptDir 'nx_build_drawing.py')
}
$targetScript = $scriptMap[$Action]

if ($Action -in @('Layout', 'Validate')) {
    if ($standalonePy -and $JobJson) {
        $oldJob = $env:NX_DRAFTING_JOB_JSON
        try {
            $env:NX_DRAFTING_JOB_JSON = (Resolve-Path -LiteralPath $JobJson).Path
            & $standalonePy $targetScript --job $env:NX_DRAFTING_JOB_JSON
            exit $LASTEXITCODE
        } finally {
            $env:NX_DRAFTING_JOB_JSON = $oldJob
        }
    } else {
        $runRes = Invoke-NxJournal -NxRoot $selectedRoot -ScriptPath $targetScript -JobJsonPath $JobJson -RunWorkDir $WorkDir
        $runRes | ConvertTo-Json -Depth 4
        exit $runRes.exit_code
    }
}

# Extract / Build always run inside NX via run_journal.exe
if (-not $JobJson -or -not (Test-Path -LiteralPath $JobJson)) {
    throw "Action '$Action' requires an existing -JobJson file."
}
if ($Action -eq 'Build' -and -not $selectedTpl.template_exists) {
    throw ("Required 58图纸 A3 template not found: {0}" -f $selectedTpl.template_file)
}

$execRes = Invoke-NxJournal -NxRoot $selectedRoot -ScriptPath $targetScript -JobJsonPath $JobJson -RunWorkDir $WorkDir
$execRes.selected_nx_root = $selectedRoot
$execRes.template_file = $selectedTpl.template_file

# Post-NX: Render monochrome vector PDF to 300-DPI pure-white PNG via Windows WinRT PDF renderer
if ($Action -eq 'Build') {
    try {
        $jobObj = Get-Content -LiteralPath $JobJson -Encoding UTF8 -Raw | ConvertFrom-Json
        $pdfPath = $jobObj.output_pdf_path
        $pngPath = $jobObj.output_png_path
        $renderer = Join-Path $ScriptDir 'render_pdf_to_png.ps1'
        if ($pdfPath -and $pngPath -and (Test-Path -LiteralPath $pdfPath) -and (Test-Path -LiteralPath $renderer)) {
            & $renderer -PdfPath $pdfPath -PngPath $pngPath -WidthPx 3508 | Out-Null
            if (Test-Path -LiteralPath $pngPath) {
                $execRes.output_png_path = $pngPath
            }
        }
    } catch {
        $execRes.png_render_warning = $_.Exception.Message
    }
}

$execRes | ConvertTo-Json -Depth 4
exit $execRes.exit_code
