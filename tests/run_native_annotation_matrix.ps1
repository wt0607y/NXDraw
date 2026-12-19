[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$OutputDirectory,
      [ValidateSet('12','2606')][string[]]$DrawingVersions=@('12','2606'),
      [switch]$IncludeAssembly)

$ErrorActionPreference='Stop'
$utf8=New-Object Text.UTF8Encoding($false,$true)
[Console]::OutputEncoding=$utf8
$fixtures=Join-Path $PSScriptRoot 'fixtures'
$scripts=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\skills\nx-iso-drafting\scripts')).ProviderPath
$resolver=Join-Path $scripts 'resolve_nx_env.ps1'
$root=[IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $root) {throw "Choose a fresh output directory: $root"}
[void][IO.Directory]::CreateDirectory($root)

function Probe($version) {
    $result=(& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $resolver -Action Probe -NxVersion $version | Out-String) | ConvertFrom-Json
    if ($LASTEXITCODE -or !$result.part_a3_template.template_exists -or
        (Get-Item -LiteralPath $result.run_journal).VersionInfo.FileVersion -notmatch ('^'+[regex]::Escape($version)+'\.')) {
        throw "NX $version and its 58 A3 template are required"
    }
    return $result
}

function Write-Job($path,$job) {
    [IO.File]::WriteAllText($path,($job | ConvertTo-Json -Depth 16),$utf8)
}

function Invoke-ProbeJournal($nx,$journal,$folder,$name,$job) {
    $jobPath=Join-Path $folder ($name+'-job.json')
    $report=Join-Path $folder ($name+'.json')
    Write-Job $jobPath $job
    $mutex=New-Object Threading.Mutex($false,'Global\NXDraw-Batch')
    $owned=$false
    try {
        try {$owned=$mutex.WaitOne(55000)} catch [Threading.AbandonedMutexException] {$owned=$true}
        if (!$owned) {throw 'NX batch mutex is busy'}
        $deadline=[DateTime]::UtcNow.AddSeconds(55)
        while (Get-Process -Name run_journal -ErrorAction SilentlyContinue) {
            if ([DateTime]::UtcNow -ge $deadline) {throw 'Existing NX run_journal.exe did not exit'}
            Start-Sleep -Milliseconds 400
        }
        $psi=New-Object Diagnostics.ProcessStartInfo
        $psi.FileName=$nx.run_journal
        $psi.Arguments='"'+(Join-Path $fixtures $journal)+'"'
        $psi.WorkingDirectory=$folder
        $psi.UseShellExecute=$false
        $psi.CreateNoWindow=$true
        $psi.RedirectStandardOutput=$true
        $psi.RedirectStandardError=$true
        $psi.StandardOutputEncoding=$utf8
        $psi.StandardErrorEncoding=$utf8
        $psi.EnvironmentVariables['UGII_BASE_DIR']=$nx.selected_nx_root
        $psi.EnvironmentVariables['UGII_SITE_DIR']=Join-Path $nx.selected_nx_root 'ZNX_Template\NX_User Defaults'
        $psi.EnvironmentVariables['UGII_TMP_DIR']=$folder
        $psi.EnvironmentVariables['PYTHONIOENCODING']='utf-8'
        $psi.EnvironmentVariables['PYTHONDONTWRITEBYTECODE']='1'
        $psi.EnvironmentVariables['NXDRAW_HANDOFF_SCRIPTS']=$scripts
        $psi.EnvironmentVariables['NXDRAW_HANDOFF_JOB']=$jobPath
        $psi.EnvironmentVariables['NXDRAW_HANDOFF_OUT']=$report
        $process=[Diagnostics.Process]::Start($psi)
        try {
            $stdout=$process.StandardOutput.ReadToEndAsync()
            $stderr=$process.StandardError.ReadToEndAsync()
            $process.WaitForExit()
            [IO.File]::WriteAllText((Join-Path $folder ($name+'.log')),$stdout.Result+[Environment]::NewLine+$stderr.Result,$utf8)
            if ($process.ExitCode -ne 0) {throw "NX journal failed. See $report"}
        } finally {$process.Dispose()}
        $result=[IO.File]::ReadAllText($report,$utf8) | ConvertFrom-Json
        if ($result.status -ne 'OK') {throw "Native fixture did not pass. See $report"}
        return $result
    } finally {
        if ($owned) {$mutex.ReleaseMutex()}
        $mutex.Dispose()
    }
}

function Invoke-Stage($action,$version,$folder,$job,$drawingKind='Part') {
    $path=Join-Path $folder ($action+'-job.json')
    Write-Job $path $job
    $result=& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $resolver -Action $action -NxVersion $version -DrawingKind $drawingKind -JobJson $path -WorkDir (Join-Path $folder 'logs')
    if ($LASTEXITCODE) {throw "$action failed for NX $version. $result"}
    Write-Host ($result -join [Environment]::NewLine)
}

$nx12=Probe '12'
$fixture=Invoke-ProbeJournal $nx12 'MakeNativeAnnotationCoupon.py' $root 'coupon' @{}
$python=$nx12.standalone_python
$env:PYTHONIOENCODING='utf-8'
$env:PYTHONDONTWRITEBYTECODE='1'

if ($IncludeAssembly) {
    $folder=Join-Path $root 'assembly'
    [void][IO.Directory]::CreateDirectory($folder)
    $assembly=Invoke-ProbeJournal $nx12 'MakeNativeAssemblyCoupon.py' $folder 'fixture' @{master_part_path=$fixture.master}
    $context=Join-Path $folder 'context.json'
    $plan=Join-Path $folder 'plan.json'
    $layout=Join-Path $folder 'layout.json'
    $validation=Join-Path $folder 'validation.json'
    Invoke-Stage Extract 12 $folder @{input_path=$assembly.master;output_context_path=$context;
        report_path=(Join-Path $folder 'extract.json');is_assembly_drawing=$true} Assembly
    & $python (Join-Path $fixtures 'PrepareNativeAssemblyCoupon.py') $context $plan
    if ($LASTEXITCODE) {throw 'Assembly plan generation failed'}
    Invoke-Stage Layout 12 $folder @{plan_path=$plan;context_path=$context;output_path=$layout} Assembly
    Invoke-Stage Validate 12 $folder @{plan_path=$layout;context_path=$context;report_path=$validation} Assembly
    $release=Join-Path $folder 'drawing'
    $job=@{plan_path=$layout;context_path=$context;validation_report_path=$validation;master_part_path=$assembly.master;
           template_file=$nx12.assembly_a3_template.template_file;output_dwg_path=(Join-Path $release 'assembly_dwg1.prt');
           output_pdf_path=(Join-Path $release 'assembly.pdf');output_png_path=(Join-Path $release 'assembly.png');
           report_path=(Join-Path $release 'build_report.json')}
    Invoke-Stage Build 12 $folder $job Assembly
    $read=Invoke-ProbeJournal $nx12 'VerifyNativeAnnotationCoupon.py' $folder 'cold-read' $job
    if (!$read.sha256_unchanged -or $read.verified.PARTS_LIST.rows[0].quantity -ne '2' -or
        $read.verified.BALLOON_1.component_name -ne 'LEFT_FIXTURE' -or
        $read.verified.DATUM_TARGET_A1.diameter_mm -ne 8) {throw 'Assembly native readback differs from the fixture'}
    Write-Host "NX 12 assembly target, occurrence-specific balloon and native 58 bill verified. $release"
}

foreach ($version in $DrawingVersions) {
    $nx=Probe $version
    $chinese=[string]([char]0x6837)+[char]0x4EF6
    $folder=Join-Path $root ('NX'+$version+'-'+$chinese)
    [void][IO.Directory]::CreateDirectory($folder)
    $context=Join-Path $folder 'context.json'
    $plan=Join-Path $folder 'plan.json'
    $layout=Join-Path $folder 'layout.json'
    $validation=Join-Path $folder 'validation.json'
    Invoke-Stage Extract $version $folder @{input_path=$fixture.master;output_context_path=$context;report_path=(Join-Path $folder 'extract.json')}
    $mode=if ($version -eq '12') {'limits'} else {'plain'}
    & $python (Join-Path $fixtures 'PrepareNativeAnnotationCoupon.py') $context $plan $mode
    if ($LASTEXITCODE) {throw 'Coupon plan generation failed'}
    Invoke-Stage Layout $version $folder @{plan_path=$plan;context_path=$context;output_path=$layout}
    Invoke-Stage Validate $version $folder @{plan_path=$layout;context_path=$context;report_path=$validation}
    $release=Join-Path $folder 'drawing'
    $job=@{plan_path=$layout;context_path=$context;validation_report_path=$validation;master_part_path=$fixture.master;
           template_file=$nx.part_a3_template.template_file;output_dwg_path=(Join-Path $release ($chinese+'_dwg1.prt'));
           output_pdf_path=(Join-Path $release ($chinese+'.pdf'));output_png_path=(Join-Path $release ($chinese+'.png'));
           report_path=(Join-Path $release 'build_report.json')}
    Invoke-Stage Build $version $folder $job
    $read=Invoke-ProbeJournal $nx 'VerifyNativeAnnotationCoupon.py' $folder 'cold-read' $job
    if (!$read.sha256_unchanged -or !$read.verified.D_05.hole_callout_mode) {throw 'Cold readback is incomplete'}
    $job.probe='raw_negative'
    $bad=Invoke-ProbeJournal $nx 'VerifyNativeAnnotationCoupon.py' $folder 'raw-negative' $job
    if (!$bad.sha256_unchanged -or !$bad.blocked) {throw 'Raw line was not rejected safely'}
    $job.probe='tree_stack'
    $stack=Invoke-ProbeJournal $nx 'VerifyNativeAnnotationCoupon.py' $folder 'frame-stack' $job
    $job.probe='stack_reopen'
    $job.output_dwg_path=$stack.candidate
    [void](Invoke-ProbeJournal $nx 'VerifyNativeAnnotationCoupon.py' $folder 'frame-stack-cold' $job)
    Write-Host "NX $version cold readback, native FCF stack and raw-line rejection passed. $release"
}
