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
    return ($Roots | Sort-Object { (Get-Item (Join-Path $_ 'NXBIN\run_journal.exe')).VersionInfo.FileVersionRaw } -Descending | Select-Object -First 1)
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
        'C:\Python314\python.exe',
        'C:\Python313\python.exe',
        'C:\Python312\python.exe',
        'C:\Python311\python.exe',
        'C:\Python310\python.exe',
        'C:\Python39\python.exe',
        'C:\Python38\python.exe',
        'C:\Python37\python.exe',
        'C:\Python36\python.exe'
    )
    if ($env:LOCALAPPDATA) {
        $userPyDirs = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Programs\Python') -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
        foreach ($d in $userPyDirs) {
            $extraCandidates += (Join-Path $d.FullName 'python.exe')
        }
    }
    foreach ($nxBase in @('C:\Program Files\Siemens')) {
        if (Test-Path -LiteralPath $nxBase -ErrorAction SilentlyContinue) {
            $nxDirs = Get-ChildItem -Path $nxBase -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
            foreach ($nd in $nxDirs) {
                $extraCandidates += (Join-Path $nd.FullName 'NXBIN\python\python.exe')
                $extraCandidates += (Join-Path $nd.FullName 'SIMULATION\samcef\Exec\Python365\python.exe')
            }
        }
    }
    foreach ($c in $extraCandidates) {
        if (Test-Path -LiteralPath $c -ErrorAction SilentlyContinue) { return $c }
    }
    return $null
}


$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

function Read-JsonFile([string]$Path) {
    return ([IO.File]::ReadAllText($Path, (New-Object Text.UTF8Encoding($false, $true))) | ConvertFrom-Json)
}
function Write-JsonFile([string]$Path, $Value) {
    [IO.File]::WriteAllText($Path, ($Value | ConvertTo-Json -Depth 32), $utf8)
}
function Get-ArtifactSha256([string]$Path) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($Path)
        try { return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '') }
        finally { $stream.Dispose() }
    } finally { $hash.Dispose() }
}
function Get-RunFile([string]$Directory, [string]$Relative) {
    if ([IO.Path]::IsPathRooted($Relative)) { throw "Unexpected absolute receipt path: $Relative" }
    $root = [IO.Path]::GetFullPath($Directory).TrimEnd('\') + '\'
    $path = [IO.Path]::GetFullPath((Join-Path $Directory $Relative))
    if (-not $path.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) { throw "Path outside release: $Relative" }
    return $path
}
function Resolve-DirectoryIdentity([string]$Path) {
    $resolved = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $dir = [IO.DirectoryInfo]$resolved
    $tail = ''
    while ($dir -and $dir.Parent) {
        if ($dir.Exists -and ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            $targets = @((Get-Item -LiteralPath $dir.FullName -Force).Target)
            if ($targets.Count -ne 1 -or -not $targets[0]) { throw "Cannot resolve work directory $Path" }
            $target = [string]$targets[0]
            if (-not [IO.Path]::IsPathRooted($target)) { $target = Join-Path $dir.Parent.FullName $target }
            return Resolve-DirectoryIdentity ([IO.Path]::Combine($target,$tail))
        }
        $tail = [IO.Path]::Combine($dir.Name,$tail)
        $dir = $dir.Parent
    }
    return $resolved
}
function Invoke-ActionProcess {
    $psi = New-Object Diagnostics.ProcessStartInfo
    if ($standalonePy -and $Action -in @('Layout','Validate')) {
        $psi.FileName = $standalonePy
        $psi.Arguments = '"' + $scriptFile + '" --job "' + (Resolve-Path -LiteralPath $JobJson).Path + '"'
    } else {
        $deadline = [DateTime]::UtcNow.AddSeconds(55)
        while (Get-Process -Name run_journal -ErrorAction SilentlyContinue) {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'Existing NX run_journal.exe did not exit' }
            Start-Sleep -Milliseconds 400
        }
        $psi.FileName = Join-Path $selectedRoot 'NXBIN\run_journal.exe'
        $psi.Arguments = '"' + (Join-Path $ScriptDir 'nx_journal.py') + '"'
    }
    $psi.WorkingDirectory = $journalTemp
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $utf8
    $psi.StandardErrorEncoding = $utf8
    $psi.EnvironmentVariables['UGII_BASE_DIR'] = $selectedRoot
    $psi.EnvironmentVariables['UGII_TMP_DIR'] = $journalTemp
    $psi.EnvironmentVariables['UGII_BACKGROUND_URL'] = 'none'
    $psi.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    $psi.EnvironmentVariables['NX_DRAFTING_JOB_JSON'] = (Resolve-Path -LiteralPath $JobJson).Path
    $psi.EnvironmentVariables['NXDRAW_RUN_ID'] = $runId
    $psi.EnvironmentVariables['NXDRAW_ACTION'] = $Action
    $psi.EnvironmentVariables['NXDRAW_TEMPLATE'] = $selectedTpl.template_file
    $psi.EnvironmentVariables['NXDRAW_RECEIPT'] = $receiptPath
    $psi.EnvironmentVariables['NXDRAW_DIAGNOSTIC'] = $failurePath
    $p = [Diagnostics.Process]::Start($psi)
    try {
        $stdout = $p.StandardOutput.ReadToEndAsync()
        $stderr = $p.StandardError.ReadToEndAsync()
        $p.WaitForExit()
        $header = "NXDraw $Action $runId " + (Resolve-Path -LiteralPath $JobJson).Path
        [IO.File]::WriteAllText($log, ($header + [Environment]::NewLine + $stdout.Result + [Environment]::NewLine + $stderr.Result), $utf8)
        return $p.ExitCode
    } finally { $p.Dispose() }
}

$installedRoots = @(Get-InstalledNxRoots)
$selectedRoot = Resolve-TargetNxRoot -Roots $installedRoots -RequestedVersion $NxVersion
$partTpl = Resolve-A3Template -NxRoot $selectedRoot -Kind 'Part'
$asmTpl = Resolve-A3Template -NxRoot $selectedRoot -Kind 'Assembly'
$selectedTpl = if ($DrawingKind -eq 'Assembly') { $asmTpl } else { $partTpl }
$standalonePy = Find-StandalonePython
if ($Action -eq 'Probe') {
    @{skill_root=$SkillRoot; profile_path=$ProfilePath; installed_nx_roots=$installedRoots;
      selected_nx_root=$selectedRoot; selected_nx_name=(Split-Path -Leaf $selectedRoot);
      run_journal=(Join-Path $selectedRoot 'NXBIN\run_journal.exe'); standalone_python=$standalonePy;
      part_a3_template=$partTpl; assembly_a3_template=$asmTpl} | ConvertTo-Json -Depth 6
    exit 0
}
if (-not $JobJson -or -not [IO.File]::Exists($JobJson)) { throw "Missing -JobJson for $Action" }
$job = Read-JsonFile $JobJson
$map = @{ Extract='nx_extract_context.py'; Layout='layout_and_scale.py'; Validate='validate_plan.py'; Build='nx_build_drawing.py' }
$scriptFile = Join-Path $ScriptDir $map[$Action]

$runId = [Guid]::NewGuid().ToString('N')
$logRoot = if ($WorkDir) { [IO.Path]::GetFullPath($WorkDir) } else { Join-Path $env:TEMP 'nx_iso_drafting_work' }
$resolvedLog = (Resolve-DirectoryIdentity $logRoot) + '\'
$protectedTemplate = (Resolve-DirectoryIdentity $selectedTpl.template_dir) + '\'
if ($resolvedLog.StartsWith($protectedTemplate,[StringComparison]::OrdinalIgnoreCase)) {
    throw "WorkDir must be outside the template directory"
}
$runDir = Join-Path $logRoot $runId
$journalTemp = $runDir
$receiptPath = Join-Path $runDir 'stage.json'
$failurePath = Join-Path $runDir 'failure.json'
$log = Join-Path $runDir 'console.log'
[void][IO.Directory]::CreateDirectory($runDir)
$mutex = New-Object Threading.Mutex($false,'Global\NXDraw-Batch')
$owned = $false
$success = $false
$receipt = $null
try {
    try { $owned = $mutex.WaitOne() } catch [Threading.AbandonedMutexException] { $owned = $true }
    # Some native CGM converters cannot open non-ASCII scratch filenames.
    if ($journalTemp -match '[^\x00-\x7F]') {
        $journalTemp = $null
        foreach ($parent in @([IO.Path]::GetTempPath(),$env:PUBLIC)) {
            if ($parent -and $parent -notmatch '[^\x00-\x7F]') {
                $candidate = Join-Path $parent ('NXDraw-' + $runId)
                if (-not (Test-Path -LiteralPath $candidate)) {
                    [void][IO.Directory]::CreateDirectory($candidate)
                    $journalTemp = $candidate
                    break
                }
            }
        }
        if (-not $journalTemp) { throw 'Cannot allocate ASCII scratch space for the NX plot converter' }
    }
    if ($Action -eq 'Build' -and -not $selectedTpl.template_exists) { throw "58 A3 template unavailable" }
    $rc = Invoke-ActionProcess
    if ($rc -ne 0) { throw "Journal exited with code $rc" }
    if ($Action -eq 'Build') {
        if (-not [IO.File]::Exists($receiptPath)) { throw "Missing current build receipt" }
        $receipt = Read-JsonFile $receiptPath
        if ($receipt.run_id -cne $runId) { throw "Build receipt run ID differs" }
        $reportFile = Get-RunFile $receipt.stage $receipt.paths.report_path
        $report = Read-JsonFile $reportFile
        if ($report.run_id -cne $runId -or $report.part_run_id -cne $runId -or
            $report.status -cne 'OK' -or @($report.errors).Count -ne 0 -or
            @($report.pending_review).Count -ne 0 -or @($report.missing_items).Count -ne 0 -or
            $report.fallbacks -ne 0 -or -not $report.source_model_untouched -or
            $report.reconciliation.verified_annotations -lt 1 -or $report.reconciliation.verified_views -lt 1 -or
            $report.reconciliation.verified_annotations -ne $report.reconciliation.required_annotations) {
            throw 'PRT verification failed'
        }
        $pdf = Get-RunFile $receipt.stage $receipt.paths.output_pdf_path
        $prt = Get-RunFile $receipt.stage $receipt.paths.output_dwg_path
        foreach ($key in @('output_pdf_path','output_dwg_path')) {
            $artifact = Get-RunFile $receipt.stage $receipt.paths.$key
            if ((Get-Item -LiteralPath $artifact).Length -le 0 -or (Get-ArtifactSha256 $artifact) -ne $report.sha256.$key) { throw "Staged artifact checksum mismatch: $key" }
        }
        $png = Get-RunFile $receipt.stage $receipt.paths.output_png_path
        $renderer = Join-Path $ScriptDir 'render_pdf_to_png.ps1'
        & $renderer -PdfPath $pdf -PngPath $png -WidthPx 4961 -ExpectedPages (@($report.sheets).Count)
        $pngFiles = @()
        for ($page = 1; $page -le @($report.sheets).Count; $page++) {
            $pagePath = if ($page -eq 1) { $png } else { Join-Path (Split-Path $png) ('{0}_p{1:D3}.png' -f [IO.Path]::GetFileNameWithoutExtension($png),$page) }
            if (-not [IO.File]::Exists($pagePath)) { throw "Missing PNG for page $page" }
            $stream=[IO.File]::OpenRead($pagePath)
            try {
                $ihdr=New-Object byte[] 24
                if ($stream.Read($ihdr,0,24) -ne 24 -or [BitConverter]::ToString($ihdr,0,8) -ne '89-50-4E-47-0D-0A-1A-0A') { throw 'Invalid PNG signature' }
                $width=($ihdr[16]*16777216)+($ihdr[17]*65536)+($ihdr[18]*256)+$ihdr[19]
                $height=($ihdr[20]*16777216)+($ihdr[21]*65536)+($ihdr[22]*256)+$ihdr[23]
                if ($width -ne 4961 -or $height -ne 3508) {throw "Invalid A3 raster size $width x $height"}
            } finally { $stream.Dispose() }
            $pngFiles += @{page=$page; sheet=$report.sheets[$page-1]; width_px=$width; height_px=$height; file=[IO.Path]::GetFileName($pagePath); sha256=(Get-ArtifactSha256 $pagePath)}
        }
        foreach ($property in $report.input_sha256.PSObject.Properties) {
            if ((Get-ArtifactSha256 $job.($property.Name)) -ne $property.Value) {throw "Input changed before publication: $($property.Name)"}
        }
        foreach ($property in $report.dependency_sha256.PSObject.Properties) {
            if ((Get-ArtifactSha256 $property.Name) -ne $property.Value) {throw "Assembly component changed before publication: $($property.Name)"}
        }
        foreach ($property in $report.protected_mtime_ns.PSObject.Properties) {
            $ticks = [IO.File]::GetLastWriteTimeUtc($property.Name).Ticks - [long]621355968000000000
            if ([string]($ticks * [long]100) -ne $property.Value) { throw "Protected file timestamp changed before publication: $($property.Name)" }
        }
        $report | Add-Member -NotePropertyName rendered_pages -NotePropertyValue $pngFiles -Force
        $report | Add-Member -NotePropertyName release_directory -NotePropertyValue $receipt.release -Force
        Write-JsonFile $reportFile $report
        [IO.Directory]::Move($receipt.stage,$receipt.release)
        $success = $true
        @{run_id=$runId; status='OK'; release_directory=$receipt.release; report_path=(Get-RunFile $receipt.release $receipt.paths.report_path); console_log=$log} | ConvertTo-Json
    } else {
        if ($job.PSObject.Properties['report_path'] -and $job.report_path) {
            $status = Read-JsonFile $job.report_path
            if (($status.PSObject.Properties['status'] -and $status.status -ceq 'ERROR') -or
                ($status.PSObject.Properties['passed'] -and -not $status.passed)) { throw 'Action report indicates failure' }
        }
        $success = $true
        @{run_id=$runId; status='OK'; exit_code=$rc; console_log=$log} | ConvertTo-Json
    }
} catch {
    $detail = if ([IO.File]::Exists($failurePath)) { (Read-JsonFile $failurePath).error } else { $_.Exception.Message }
    if (-not [IO.File]::Exists($failurePath)) {
        Write-JsonFile $failurePath @{run_id=$runId;stage=$Action;status='ERROR';error=$detail;errors=@($detail)}
    }
    [Console]::Error.WriteLine( (@{status='ERROR';run_id=$runId;error=$detail;failure_report=$failurePath;console_log=$log} | ConvertTo-Json -Compress) )
} finally {
    try {
        if (-not $success -and [IO.File]::Exists($receiptPath)) {
            $tmp = Read-JsonFile $receiptPath
            $abs = [IO.Path]::GetFullPath($tmp.stage)
            $parent = [IO.Path]::GetFullPath([IO.Path]::GetDirectoryName($tmp.release))
            if ($tmp.run_id -ceq $runId -and [IO.Path]::GetDirectoryName($abs) -eq $parent -and
                [IO.Path]::GetFileName($abs) -ceq ('.nxdraw-' + $runId + '.partial') -and [IO.Directory]::Exists($abs)) {
                $item = Get-Item -LiteralPath $abs -Force
                if (-not ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { Remove-Item -LiteralPath $abs -Recurse -Force }
            }
        }
    } finally {
        if ($journalTemp -and $journalTemp -ne $runDir -and (Test-Path -LiteralPath $journalTemp)) {
            $scratch = Get-Item -LiteralPath $journalTemp -Force
            $allowed = @([IO.Path]::GetTempPath(),$env:PUBLIC) | Where-Object { $_ } | ForEach-Object { [IO.Path]::GetFullPath($_).TrimEnd('\') }
            if ($scratch.Name -ceq ('NXDraw-' + $runId) -and $allowed -contains $scratch.Parent.FullName -and
                -not ($scratch.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                Remove-Item -LiteralPath $scratch.FullName -Recurse -Force -ErrorAction Continue
            }
        }
        if ($owned) { $mutex.ReleaseMutex() }; $mutex.Dispose()
    }
}
if (-not $success) { exit 1 }
exit 0
