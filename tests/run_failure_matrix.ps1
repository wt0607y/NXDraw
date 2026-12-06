param([Parameter(Mandatory=$true)][string]$EvidenceDir,
      [string]$Nx12BaselineJob, [string]$Nx2606BaselineJob)
$ErrorActionPreference='Stop'
$utf8=New-Object Text.UTF8Encoding($false,$true)
$runner=Join-Path $PSScriptRoot '../skills/nx-iso-drafting/scripts/resolve_nx_env.ps1'
$root=Join-Path ([IO.Path]::GetFullPath($EvidenceDir)) ('失败验证-'+[Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($root)
$results=@()
foreach($version in @('12','2606')){
    $probe=(& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $runner -NxVersion $version -Action Probe | Out-String) | ConvertFrom-Json
    $baseline = if ($version -eq '12') { $Nx12BaselineJob } else { $Nx2606BaselineJob }
    $cases = @('missing','report_alias','template_alias')
    if ($baseline) { $cases += 'staged_failure' }
    foreach($case in $cases){
        $work=Join-Path $root ($version+'-'+$case)
        [void][IO.Directory]::CreateDirectory($work)
        $job=@{master_part_path=(Join-Path $work '模型.prt');template_file=$probe.part_a3_template.template_file;
            plan_path=(Join-Path $work 'plan.json');context_path=(Join-Path $work 'context.json');
            report_path=(Join-Path $work 'report.json');output_dwg_path=(Join-Path $work 'old.prt');
            output_pdf_path=(Join-Path $work 'old.pdf');output_png_path=(Join-Path $work 'new.png');overwrite=$true}
        if($case -ne 'missing'){[IO.File]::WriteAllBytes($job.master_part_path,[byte[]](1,2,3))}
        foreach($key in @('plan_path','context_path')){[IO.File]::WriteAllText($job[$key],'{"材料":"铝，± ⌀ ⌓"}',$utf8)}
        foreach($key in @('output_dwg_path','output_pdf_path')){[IO.File]::WriteAllBytes($job[$key],[byte[]](4,5,6))}
        $protected=@($job.template_file,$job.plan_path,$job.context_path,$job.output_dwg_path,$job.output_pdf_path)
        if($case -ne 'missing'){$protected += $job.master_part_path}
        if($case -eq 'report_alias'){$job.report_path=$job.plan_path}
        if($case -eq 'template_alias'){
            $copy=Join-Path $work '58-template-copy.prt'
            [IO.File]::Copy($job.template_file,$copy)
            $protected+=$copy
            $job.template_file=$copy
            $job.output_dwg_path=$copy
        }
        $priorPng = $false
        if ($case -eq 'staged_failure') {
            $source=([IO.File]::ReadAllText($baseline,$utf8)|ConvertFrom-Json)
            [IO.File]::Copy($source.master_part_path,$job.master_part_path,$true)
            [IO.File]::Copy($source.plan_path,$job.plan_path,$true)
            $context=[IO.File]::ReadAllText($source.context_path,$utf8)
            $original=ConvertTo-Json -Compress -InputObject ([string]$source.master_part_path)
            $copy=ConvertTo-Json -Compress -InputObject ([string]$job.master_part_path)
            # Rebind both the source and every persistent model-face identifier
            # to the byte-identical test copy. The intentionally impossible SHIFT
            # then fails after staging and creation of real native drawing views.
            [IO.File]::WriteAllText($job.context_path,$context.Replace($original,$copy),$utf8)
            foreach ($key in @('output_dwg_path','output_pdf_path','output_png_path','report_path')) {
                [IO.File]::Copy($source.$key,$job[$key],$true)
            }
            $priorPng=$true
            $job.visual_review_path=Join-Path $work '审图.json'
            $review=@{layout_patches=@(@{target_id='D_01';action='SHIFT';shift_dx_mm=10000;shift_dy_mm=10000})}
            [IO.File]::WriteAllText($job.visual_review_path,($review|ConvertTo-Json -Depth 6),$utf8)
            $protected+=@($job.visual_review_path,$job.output_png_path,$job.report_path)
        }
        $before=@{};foreach($f in $protected){$before[$f]=(Get-FileHash -LiteralPath $f).Hash}
        $jp=Join-Path $work '作业.json';[IO.File]::WriteAllText($jp,($job|ConvertTo-Json),$utf8)
        $ErrorActionPreference='Continue'
        $lines=& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $runner -Action Build -NxVersion $version -JobJson $jp -WorkDir $work 2>&1
        $rc=$LASTEXITCODE
        $ErrorActionPreference='Stop'
        if($rc -eq 0 -or ((Test-Path -LiteralPath $job.output_png_path) -ne $priorPng)){throw "Failed negative test $version $case"}
        foreach($f in $protected){if((Get-FileHash -LiteralPath $f).Hash -ne $before[$f]){throw "Modified input $f"}}
        $diag=Get-ChildItem -LiteralPath $work -Recurse -Filter 'failure.json' | Select-Object -First 1
        if(-not $diag){throw "Missing diagnostic in $work"}
        $failure=([IO.File]::ReadAllText($diag.FullName,$utf8)|ConvertFrom-Json)
        $console=Join-Path $diag.DirectoryName 'console.log'
        $bytes=[IO.File]::ReadAllBytes($console)
        if(-not $utf8.GetString($bytes).Contains('作业.json')){throw 'Unicode job name lost in console log'}
        if ($case -eq 'staged_failure' -and $failure.step -ne 'annotations'){throw "Unexpected failure stage: $($failure.error)"}
        $results+=@{nx=$version;case=$case;exit=$rc;error=$failure.error;protected_sha256=$before;png_created=$false;prior_png_preserved=$priorPng;
            console_utf8_header=[BitConverter]::ToString($bytes,0,[Math]::Min(4,$bytes.Length));diagnostic=$diag.FullName}
    }
}
$file=Join-Path $root 'matrix.json'
[IO.File]::WriteAllText($file,($results|ConvertTo-Json -Depth 6),$utf8)
Write-Output $file
