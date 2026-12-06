[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$PdfPath, [Parameter(Mandatory=$true)][string]$PngPath,
      [ValidateRange(1,32767)][int]$WidthPx=4961, [int]$ExpectedPages=0)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if($PSVersionTable.PSEdition -ne 'Desktop'){
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $PSCommandPath -PdfPath $PdfPath -PngPath $PngPath -WidthPx $WidthPx -ExpectedPages $ExpectedPages
    if($LASTEXITCODE -ne 0){throw 'Windows PowerShell WinRT renderer failed'}
    return
}
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType=WindowsRuntime]
$null = [Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]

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


Add-Type -AssemblyName System.Drawing
function Encode-A3Png([byte[]]$Bytes, [int]$Width, [int]$Height) {
    # WinRT destination dimensions are DIPs on some Windows versions. At 150%
    # desktop scaling a request for 4961 px renders 7442 actual bitmap pixels.
    $inputStream = New-Object IO.MemoryStream(,$Bytes)
    $source = $target = $graphics = $encoded = $null
    try {
        $source = [Drawing.Image]::FromStream($inputStream)
        if ($source.Width -lt $Width -or $source.Height -lt $Height) {
            throw "WinRT rasterized fewer pixels than requested: $($source.Width)x$($source.Height)"
        }
        $target = New-Object Drawing.Bitmap($Width, $Height, [Drawing.Imaging.PixelFormat]::Format24bppRgb)
        $target.SetResolution([single]($Width * 25.4 / 420), [single]($Height * 25.4 / 297))
        $graphics = [Drawing.Graphics]::FromImage($target)
        $graphics.Clear([Drawing.Color]::White)
        $graphics.InterpolationMode = [Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $graphics.PixelOffsetMode = [Drawing.Drawing2D.PixelOffsetMode]::HighQuality
        $rect = New-Object Drawing.Rectangle(0,0,$Width,$Height)
        $graphics.DrawImage($source,$rect,0,0,$source.Width,$source.Height,[Drawing.GraphicsUnit]::Pixel)
        $encoded = New-Object IO.MemoryStream
        $target.Save($encoded,[Drawing.Imaging.ImageFormat]::Png)
        $result = $encoded.ToArray()
        $observedWidth = [Net.IPAddress]::NetworkToHostOrder([BitConverter]::ToInt32($result,16))
        $observedHeight = [Net.IPAddress]::NetworkToHostOrder([BitConverter]::ToInt32($result,20))
        if($observedWidth -ne $Width -or $observedHeight -ne $Height){ throw "Encoded A3 PNG dimensions differ" }
        return ,$result
    } finally {
        foreach($object in @($graphics,$target,$source,$inputStream,$encoded)){ if($null -ne $object){$object.Dispose()} }
    }
}

$fullPdf=(Resolve-Path -LiteralPath $PdfPath).Path
$first=[IO.Path]::GetFullPath($PngPath)
$outDir=[IO.Path]::GetDirectoryName($first)
[void][IO.Directory]::CreateDirectory($outDir)
$file=Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($fullPdf)) ([Windows.Storage.StorageFile])
$pdf=Await-Op ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
if($pdf.PageCount -lt 1 -or ($ExpectedPages -and $pdf.PageCount -ne $ExpectedPages)){throw "Unexpected PDF page count $($pdf.PageCount); expected $ExpectedPages"}
for($i=0;$i -lt $pdf.PageCount;$i++){
    $dest=if($i -eq 0){$first}else{Join-Path $outDir ('{0}_p{1:D3}.png' -f [IO.Path]::GetFileNameWithoutExtension($first),($i+1))}
    if([IO.File]::Exists($dest)){throw "Preserving existing PNG $dest"}
    $page=$pdf.GetPage($i)
    $stream=New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    try{
        $size=$page.Size
        if([Math]::Abs($size.Width*25.4/96-420) -gt 1 -or [Math]::Abs($size.Height*25.4/96-297) -gt 1){throw "Expected landscape A3 at PDF page $($i+1)"}
        $opts=New-Object Windows.Data.Pdf.PdfPageRenderOptions
        $opts.DestinationWidth=[uint32]$WidthPx
        $opts.DestinationHeight=[uint32][Math]::Round($WidthPx*297/420)
        Await-Action ($page.RenderToStreamAsync($stream,$opts))
        $reader=New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
        try{
            $null=Await-Op ($reader.LoadAsync([uint32]$stream.Size)) ([uint32])
            $bytes=New-Object byte[] ([int]$stream.Size)
            $reader.ReadBytes($bytes)
        }finally{$reader.Dispose()}
        if($bytes.Length -lt 24 -or [BitConverter]::ToString($bytes,0,8) -ne '89-50-4E-47-0D-0A-1A-0A'){throw 'WinRT did not return a PNG'}
        $bytes = Encode-A3Png $bytes $WidthPx ([int][Math]::Round($WidthPx*297/420))
        $sink=[IO.File]::Open($dest,[IO.FileMode]::CreateNew)
        try{$sink.Write($bytes,0,$bytes.Length)}finally{$sink.Dispose()}
    }finally{$stream.Dispose();$page.Dispose()}
}
