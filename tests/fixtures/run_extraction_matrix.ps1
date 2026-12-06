param(
    [Parameter(Mandatory=$true)][ValidateSet('12','2606')][string]$NxVersion,
    [Parameter(Mandatory=$true)][string]$OutputDirectory,
    [string]$PartsDirectory
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$launch = Join-Path $repo 'skills/nx-iso-drafting/scripts/resolve_nx_env.ps1'
$out = [IO.Path]::GetFullPath($OutputDirectory)
if ([IO.Directory]::Exists($out)) { throw "A new evidence directory is required: $out" }
[IO.Directory]::CreateDirectory($out) | Out-Null
$utf8 = New-Object Text.UTF8Encoding($false)
function Save-Json($path, $value) {
    [IO.File]::WriteAllText($path, ($value | ConvertTo-Json -Depth 16), $utf8)
}
function Check($condition, $description) {
    if (-not $condition) { throw "Verification failed: $description" }
}
function Run-Extract([string]$name, [string]$file, $options) {
    $dir = Join-Path $out $name
    [IO.Directory]::CreateDirectory($dir) | Out-Null
    $job = @{input_path=(Join-Path $parts $file); output_context_path=(Join-Path $dir 'context.json'); report_path=(Join-Path $dir 'report.json')}
    foreach ($key in $options.Keys) { $job[$key] = $options[$key] }
    $jobPath = Join-Path $dir 'job.json'
    Save-Json $jobPath $job
    & powershell -NoProfile -ExecutionPolicy Bypass -File $launch -Action Extract -NxVersion $NxVersion -JobJson $jobPath > (Join-Path $dir 'launcher.log') 2>&1
    Check ($LASTEXITCODE -eq 0) "Extract $name, see $dir"
    return (Get-Content -Raw -Encoding UTF8 -LiteralPath $job.output_context_path | ConvertFrom-Json)
}
try {
    if ($PartsDirectory) {
        $parts = (Resolve-Path -LiteralPath $PartsDirectory).Path
    } else {
        $parts = Join-Path $out 'parts'
        $probe = (& powershell -NoProfile -ExecutionPolicy Bypass -File $launch -Action Probe -NxVersion $NxVersion | Out-String | ConvertFrom-Json)
        $env:NX_DRAW_FIXTURE_DIR = $parts
        $env:UGII_BASE_DIR = Split-Path -Parent (Split-Path -Parent $probe.run_journal)
        $env:UGII_BACKGROUND_URL = 'none'
        $env:UGII_TMP_DIR = Join-Path $out 'fixture-tmp'
        [IO.Directory]::CreateDirectory($env:UGII_TMP_DIR) | Out-Null
        $mutex = New-Object Threading.Mutex($false,'Global\NXDraw-Batch')
        $owned = $false
        try {
            try { $owned=$mutex.WaitOne() } catch [Threading.AbandonedMutexException] { $owned=$true }
            Push-Location -LiteralPath $env:UGII_TMP_DIR
            try {
                $ErrorActionPreference = 'Continue'
                & $probe.run_journal (Join-Path $PSScriptRoot 'MakeExtractionFixture.cs') > (Join-Path $out 'fixture.log') 2>&1
                $fixtureExit = $LASTEXITCODE
                $ErrorActionPreference = 'Stop'
                Check ($fixtureExit -eq 0) "fixture journal exit code $fixtureExit"
            }
            finally { Pop-Location }
        } finally {
            if ($owned) { $mutex.ReleaseMutex() }
            $mutex.Dispose()
        }
    }
    Check (Test-Path -LiteralPath (Join-Path $parts 'fixture-ready.txt')) "fixture"
    $inputs = @{}
    foreach ($file in Get-ChildItem -LiteralPath $parts -Filter '*.prt' -File) {
        $inputs[$file.FullName] = @{sha=(Get-FileHash -LiteralPath $file.FullName).Hash; ticks=$file.LastWriteTimeUtc.Ticks}
    }
    $inch = Run-Extract 'inch' 'inch_plate.prt' @{}
    Check ([Math]::Abs($inch.bounding_box_mm[0]-50.8) -lt 0.02) "inch length"
    Check ($inch.source_units -eq 'inch') "recorded original units"
    $trimmedArea = (50.8*25.4)-[Math]::PI*[Math]::Pow(6.35/2.0,2)
    Check (@($inch.features | Where-Object { $_.area_mm2 -and [Math]::Abs($_.area_mm2-$trimmedArea) -lt 0.01 }).Count -eq 2) "trimmed area in square millimeters"
    Check (@($inch.features | Where-Object { $_.is_internal -and [Math]::Abs($_.diameter_mm-6.35) -lt 0.01 }).Count -eq 1) "inch hole"
    $metric = Run-Extract 'metric' 'metric_bracket.prt' @{}
    $holes = @($metric.features | Where-Object { $_.is_internal } | Sort-Object { $_.centroid_mm[0] })
    Check ($holes.Count -eq 2) "two independent holes"
    Check ([Math]::Abs($holes[0].wall_evidence.min_wall_mm-0.2) -lt 0.02) "notch wall"
    Check ([Math]::Abs($holes[0].min_neighbor_hole_center_dist_mm-7) -lt 0.01) "neighbor center distance"
    Check ($holes[0].wall_evidence.neighbor_holes[0].feat_id -eq $holes[1].feat_id) "neighbor reference"
    Check ($metric.material -eq 'Fixture Al' -and $metric.surface_treatment -eq 'Fixture anodize') "attributes"
    $assembly = Run-Extract 'assembly' 'mixed_assembly.prt' @{is_assembly_drawing=$true}
    $extents = @(120,60,22.7)
    for ($i=0; $i -lt 3; $i++) {
        Check ([Math]::Abs($assembly.bounding_box_mm[$i]-$extents[$i]) -lt 0.03) "assembly extent $i"
    }
    $paths = @($assembly.features | ForEach-Object { $_.source_faces } | Where-Object { $_ -and [IO.Path]::GetFileName($_.part_path) -eq 'inch_plate.prt' } | ForEach-Object { $_.occurrence_path } | Sort-Object -Unique)
    Check ($paths.Count -eq 2) "two distinct occurrences"
    $instances = @()
    for ($i=0; $i -lt $paths.Count; $i++) {
        $ctx = Run-Extract ("instance"+$i) 'mixed_assembly.prt' @{target_component_path=$paths[$i]}
        $instances += $ctx
        Check ($ctx.assembly_evidence_counts.explicit_failed -eq 0) "constraint read errors"
    }
    $matched = @($instances | Where-Object { $_.assembly_evidence_counts.explicit_matched -gt 0 })
    Check ($matched.Count -eq 1) "exactly one occurrence has an explicit mating reference"
    foreach ($path in $inputs.Keys) {
        Check ($inputs[$path].sha -ceq (Get-FileHash -LiteralPath $path).Hash) "source bytes $path"
        Check ($inputs[$path].ticks -eq (Get-Item -LiteralPath $path).LastWriteTimeUtc.Ticks) "source time $path"
    }
    Save-Json (Join-Path $out 'summary.json') @{passed=$true; nx=$NxVersion; source=$parts; source_untouched=$true; assembly_mm=$assembly.bounding_box_mm; hole_wall_mm=$holes[0].wall_evidence.min_wall_mm; neighbor_mm=$holes[0].min_neighbor_hole_center_dist_mm; instance_paths=$paths; counts=@($instances | ForEach-Object { $_.assembly_evidence_counts }); measured_area_mm2=@($inch.features | Where-Object { $_.area_mm2 } | ForEach-Object { $_.area_mm2 })}
} catch {
    Save-Json (Join-Path $out 'summary.json') @{passed=$false; nx=$NxVersion; error=$_.ToString()}
    throw
}
