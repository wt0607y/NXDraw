[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$NxVersion,
      [Parameter(Mandatory=$true)][string]$OutputDirectory,
      [ValidateSet('Hip_Housing_L','Robot_Link','Mounting_Plate','Offset_Bracket')]
      [string[]]$Parts = @('Hip_Housing_L','Robot_Link','Mounting_Plate','Offset_Bracket'),
      [switch]$UseVisualPatches)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$utf8 = New-Object Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$fixtures = Join-Path $PSScriptRoot 'fixtures'
$resolver = Join-Path $PSScriptRoot '../skills/nx-iso-drafting/scripts/resolve_nx_env.ps1'
$root = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $root) { throw "Choose a fresh test directory: $root" }
[void][IO.Directory]::CreateDirectory($root)
$installation = (& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $resolver -Action Probe -NxVersion $NxVersion | Out-String) | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $installation.part_a3_template.template_exists) { throw "Probe failed" }
$template = $installation.part_a3_template.template_file
function Write-Job($Path, $Fields) {
    [IO.File]::WriteAllText($Path, ($Fields | ConvertTo-Json -Depth 20), $utf8)
}
function Run-Stage($Action, $Fields, $Directory) {
    $path = Join-Path $Directory ($Action+'-'+[Guid]::NewGuid().ToString('N')+'.json')
    Write-Job $path $Fields
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $resolver -Action $Action -NxVersion $NxVersion -JobJson $path -WorkDir (Join-Path $Directory 'logs')
    if ($LASTEXITCODE -ne 0) { throw "$Action failed using $path" }
}
function Run-Fixture($Script, $Fields, $Directory) {
    $path = Join-Path $Directory ([Guid]::NewGuid().ToString('N')+'.json')
    Write-Job $path $Fields
    $mutex = New-Object Threading.Mutex($false,'Global\NXDraw-Batch')
    try {
        try { [void]$mutex.WaitOne() } catch [Threading.AbandonedMutexException] {}
        $env:UGII_BASE_DIR = $installation.selected_nx_root
        $env:UGII_TMP_DIR = $Directory
        $env:NX_DRAFTING_JOB_JSON = $path
        $env:PYTHONIOENCODING = 'utf-8'
        & $installation.run_journal (Join-Path $fixtures $Script)
        if ($LASTEXITCODE -ne 0) { throw "Fixture journal failed using $path" }
    } finally { $mutex.ReleaseMutex(); $mutex.Dispose() }
}
$models = Join-Path $root 'models'
$bracketModels = Join-Path $root 'offset-model'
if (@($Parts | Where-Object {$_ -ne 'Offset_Bracket'}).Count) {
    $env:NX_DRAW_FIXTURE_DIR = $models
    $env:NX_DRAW_DATUM_FIXTURE = '0'
    Run-Fixture 'MakeDrawingFixtures.cs' @{} $root
}
if ($Parts -contains 'Offset_Bracket') {
    $env:NX_DRAW_FIXTURE_DIR = $bracketModels
    $env:NX_DRAW_DATUM_FIXTURE = '1'
    Run-Fixture 'MakeDrawingFixtures.cs' @{} $root
}
$samples = @{ Hip_Housing_L='01_joint_housing'; Robot_Link='02_robot_leg_link'; Mounting_Plate='03_mounting_plate' }
function Test-DrawingCase([string]$name) {
    $folder = Join-Path $root $name
    [void][IO.Directory]::CreateDirectory($folder)
    $modelDirectory = if ($name -eq 'Offset_Bracket') {$bracketModels} else {$models}
    $master = Join-Path $modelDirectory ($name+'.prt')
    $context = Join-Path $folder 'context.json'
    $bound = Join-Path $folder 'bound.json'
    $layout = Join-Path $folder 'layout.json'
    $validation = Join-Path $folder 'validation.json'
    $delivery = Join-Path $folder 'delivery'
    Run-Stage Extract @{input_path=$master; output_context_path=$context; report_path=(Join-Path $folder 'extract.json')} $folder
    $bind = @{operation='bind'; context_path=$context; face_table=(Join-Path $modelDirectory 'source_faces.tsv'); output_path=$bound}
    Run-Fixture 'RunFixtureJournal.py' $bind $folder
    Run-Stage Layout @{plan_path=$bound; context_path=$context; output_path=$layout} $folder
    if ($name -eq 'Mounting_Plate') {
        $projections = Join-Path $folder 'projected-edges.json'
        Run-Fixture 'RunFixtureJournal.py' @{operation='inspect'; master_part_path=$master; template_file=$template;
            plan_path=$layout; context_path=$context; report_path=$projections; output_dwg_path=(Join-Path $folder 'projection.prt')} $folder
        $bind.projections = $projections
        $bind.output_path = Join-Path $folder 'bound-edges.json'
        Run-Fixture 'RunFixtureJournal.py' $bind $folder
        $layout = Join-Path $folder 'final-layout.json'
        Run-Stage Layout @{plan_path=$bind.output_path; context_path=$context; output_path=$layout} $folder
    }
    Run-Stage Validate @{plan_path=$layout; context_path=$context; report_path=$validation} $folder
    $build = @{master_part_path=$master; template_file=$template; plan_path=$layout; context_path=$context;
        validation_report_path=$validation; output_dwg_path=(Join-Path $delivery ($name+'_dwg1.prt'));
        output_pdf_path=(Join-Path $delivery ($name+'_dwg1.pdf')); output_png_path=(Join-Path $delivery ($name+'_dwg1.png'));
        report_path=(Join-Path $delivery 'build_report.json')}
    $patches = Join-Path $installation.skill_root ('examples/' + $samples[$name] + '/visual_review.json')
    if ($UseVisualPatches -and $samples.ContainsKey($name) -and (Test-Path -LiteralPath $patches)) {
        $build.visual_review_path = Join-Path $folder 'visual_review.json'
        [IO.File]::Copy($patches, $build.visual_review_path, $false)
    }
    Run-Stage Build $build $folder
}

$failures = @()
foreach ($name in $Parts) {
    try { Test-DrawingCase $name }
    catch {
        $failures += $name
        [Console]::Error.WriteLine("$name failed. " + $_.Exception.Message)
    }
}
if ($failures.Count) { throw ('Failed drawing cases: ' + ($failures -join ', ')) }
