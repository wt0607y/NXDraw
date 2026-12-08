<#
.SYNOPSIS
Export selected 2D drawing pages (and optional paired 3D isometric pages) from a scanned
mechanical drawing atlas PDF (e.g. 《新标准机械图图集》) into crisp PNG images using the
Windows native WinRT PDF engine (zero external dependencies).

.EXAMPLE
powershell -NoProfile -ExecutionPolicy Bypass -File skills\nx-iso-drafting\scripts\extract_atlas_pages.ps1 `
    -PdfPath "C:\Users\Administrator\Downloads\（印前原版）新标准机械图图集_9787111805045.pdf" `
    -Pages "6,37,41,67,119,167,179" `
    -OutDir "c:\Grind\codex\NX\NXDraw\scratch\atlas_pages" `
    -WidthPx 2200
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$PdfPath,
    [Parameter(Mandatory = $true)][string]$Pages,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [ValidateRange(600, 6000)][int]$WidthPx = 2200
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($PSVersionTable.PSEdition -ne 'Desktop') {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $PSCommandPath `
        -PdfPath $PdfPath -Pages $Pages -OutDir $OutDir -WidthPx $WidthPx
    if ($LASTEXITCODE -ne 0) { throw 'Windows PowerShell WinRT PDF exporter failed' }
    return
}

Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Drawing
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]
$null = [Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
})[0]

function Await-Op($WinRtOp, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtOp))
    $netTask.Wait()
    return $netTask.Result
}
function Await-Action($WinRtAct) {
    $netTask = $asTaskAction.Invoke($null, @($WinRtAct))
    $netTask.Wait()
}

$fullPdf = (Resolve-Path -LiteralPath $PdfPath).Path
$fullOut = [IO.Path]::GetFullPath($OutDir)
[void][IO.Directory]::CreateDirectory($fullOut)

$file = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($fullPdf)) ([Windows.Storage.StorageFile])
$pdf = Await-Op ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])

$pageList = New-Object System.Collections.Generic.List[int]
foreach ($tok in ($Pages -split '[,;\s]+')) {
    $t = $tok.Trim()
    if (-not $t) { continue }
    if ($t -match '^(\d+)-(\d+)$') {
        $lo = [int]$Matches[1]; $hi = [int]$Matches[2]
        for ($p = $lo; $p -le $hi; $p++) { $pageList.Add($p) }
    } elseif ($t -match '^\d+$') {
        $pageList.Add([int]$t)
    } else {
        throw "Invalid page token: $t"
    }
}

$exported = @()
foreach ($pageNum in $pageList) {
    if ($pageNum -lt 1 -or $pageNum -gt $pdf.PageCount) {
        Write-Warning "Skipping out-of-range page $pageNum (PDF has $($pdf.PageCount) pages)"
        continue
    }
    $page = $pdf.GetPage([uint32]($pageNum - 1))
    $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    try {
        $size = $page.Size
        $opts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
        $opts.DestinationWidth = [uint32]$WidthPx
        $opts.DestinationHeight = [uint32][Math]::Round($WidthPx * $size.Height / [Math]::Max($size.Width, 1.0))
        Await-Action ($page.RenderToStreamAsync($stream, $opts))
        $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
        try {
            $null = Await-Op ($reader.LoadAsync([uint32]$stream.Size)) ([uint32])
            $bytes = New-Object byte[] ([int]$stream.Size)
            $reader.ReadBytes($bytes)
        } finally {
            $reader.Dispose()
        }
        $dest = Join-Path $fullOut ('page_{0:D3}.png' -f $pageNum)
        [IO.File]::WriteAllBytes($dest, $bytes)
        $exported += $dest
    } finally {
        $stream.Dispose()
        $page.Dispose()
    }
}

Write-Output ("Exported {0} page(s) to {1}" -f $exported.Count, $fullOut)
foreach ($p in $exported) { Write-Output "  $p" }
