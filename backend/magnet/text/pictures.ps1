# The process that reads pictures, run by reader.py in Windows PowerShell 5.1 (D66, D70).
# It gets the bytes of one file after the other and gives the text back. It never opens a
# file. It ends when its input closes. ASCII only, and no content in any message.
#
# A request is a line of JSON (kind, size, pages) and then the bytes. An answer is one line.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$source = [Console]::OpenStandardInput()
$target = [Console]::OpenStandardOutput()

function Send([string]$line) {
    $bytes = [Text.Encoding]::UTF8.GetBytes($line + "`n")
    $target.Write($bytes, 0, $bytes.Length)
    $target.Flush()
}

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]

$methods = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 }
$withResult = @($methods | Where-Object {
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$without = @($methods | Where-Object {
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]

function Wait-For($operation, $type) {
    if ($type) { $task = $withResult.MakeGenericMethod($type).Invoke($null, @($operation)) }
    else { $task = $without.Invoke($null, @($operation)) }
    $null = $task.Wait()
    if ($type) { $task.Result }
}

# The French one reads English as well; the English one loses the accents.
$engine = $null
foreach ($name in 'fr-FR', 'en-US') {
    if (-not $engine) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage(
            [Windows.Globalization.Language]::new($name))
    }
}
if (-not $engine) { Send 'no recogniser'; exit 1 }

$TILE = [Math]::Min(4000, [Windows.Media.Ocr.OcrEngine]::MaxImageDimension)
$OVERLAP = 200          # higher than a line of text, so that no line is only cut in two
$MAX_PIXELS = 100000000
$SMALL = 40             # an icon
$FRAMES = 20            # pages of a TIFF
$DPI = 200
$ENOUGH = 30            # seconds; then the pages read so far have to do

function Read-Frame($frame) {
    $width = [long]$frame.OrientedPixelWidth
    $height = [long]$frame.OrientedPixelHeight
    if ($width * $height -gt $MAX_PIXELS) { throw 'too_large' }
    if ($width -lt $SMALL -or $height -lt $SMALL) { return }
    for ($y = 0; $y -eq 0 -or $y + $OVERLAP -lt $height; $y += $TILE - $OVERLAP) {
        for ($x = 0; $x -eq 0 -or $x + $OVERLAP -lt $width; $x += $TILE - $OVERLAP) {
            if ($clock.Elapsed.TotalSeconds -gt $ENOUGH) { $script:cut = $true; return }
            $part = [Windows.Graphics.Imaging.BitmapTransform]::new()
            if ($width -gt $TILE -or $height -gt $TILE) {
                $bounds = [Windows.Graphics.Imaging.BitmapBounds]::new()
                $bounds.X = $x
                $bounds.Y = $y
                $bounds.Width = [Math]::Min($TILE, $width - $x)
                $bounds.Height = [Math]::Min($TILE, $height - $y)
                $part.Bounds = $bounds
            }
            $bitmap = Wait-For ($frame.GetSoftwareBitmapAsync('Bgra8', 'Premultiplied', $part,
                'RespectExifOrientation', 'DoNotColorManage')) ([Windows.Graphics.Imaging.SoftwareBitmap])
            try {
                $result = Wait-For ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                foreach ($line in $result.Lines) { $null = $text.Append($line.Text).Append("`n") }
            }
            finally { $bitmap.Dispose() }
        }
    }
}

function Read-Picture($stream) {
    $decoder = Wait-For ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) `
        ([Windows.Graphics.Imaging.BitmapDecoder])
    $count = 1          # of a moving picture only the first one
    if ($decoder.DecoderInformation.CodecId -eq [Windows.Graphics.Imaging.BitmapDecoder]::TiffDecoderId) {
        $count = [Math]::Min($decoder.FrameCount, $FRAMES)
        if ($decoder.FrameCount -gt $FRAMES) { $script:cut = $true }
    }
    for ($n = 0; $n -lt $count; $n++) {
        Read-Frame (Wait-For ($decoder.GetFrameAsync($n)) ([Windows.Graphics.Imaging.BitmapFrame]))
    }
}

function Read-Pages($stream, $pages) {
    $document = Wait-For ([Windows.Data.Pdf.PdfDocument]::LoadFromStreamAsync($stream)) `
        ([Windows.Data.Pdf.PdfDocument])
    $last = $null
    foreach ($number in $pages) {
        if ($clock.Elapsed.TotalSeconds -gt $ENOUGH) { $script:cut = $true; break }
        $page = $document.GetPage([uint32]$number)
        $picture = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
        try {
            $options = [Windows.Data.Pdf.PdfPageRenderOptions]::new()
            $scale = [Math]::Min($DPI / 96, $TILE / [Math]::Max($page.Size.Width, $page.Size.Height))
            $options.DestinationWidth = [Math]::Max(1, [Math]::Floor($page.Size.Width * $scale))
            $options.DestinationHeight = [Math]::Max(1, [Math]::Floor($page.Size.Height * $scale))
            Wait-For ($page.RenderToStreamAsync($picture, $options))
            Read-Picture $picture
            $read.Add([int]$number)
        }
        catch {             # one bad page does not spoil the others
            if ((Get-Problem $_.Exception) -eq 'too_much') { throw }
            $last = $_
            $script:cut = $true
        }
        finally { $picture.Dispose(); $page.Dispose() }
    }
    if ($last -and $read.Count -eq 0) { throw $last }
}

function Get-Problem($exception) {
    for ($e = $exception; $e; $e = $e.InnerException) {
        if ($e.Message -eq 'too_large') { return 'too_large' }
        if ($e -is [OutOfMemoryException] -or $e.HResult -eq 0x8007000E) { return 'too_much' }
    }
    'damaged'
}

Send 'ready'
while ($true) {
    $header = [IO.MemoryStream]::new()
    while (($byte = $source.ReadByte()) -ge 0 -and $byte -ne 10) { $header.WriteByte($byte) }
    if ($byte -lt 0) { exit 0 }
    $request = [Text.Encoding]::UTF8.GetString($header.ToArray()) | ConvertFrom-Json
    $data = [byte[]]::new($request.size)
    for ($at = 0; $at -lt $data.Length; $at += $got) {
        $got = $source.Read($data, $at, $data.Length - $at)
        if ($got -le 0) { exit 0 }
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $text = [Text.StringBuilder]::new()
    $read = [Collections.Generic.List[int]]::new()
    $cut = $false
    $stream = $null
    try {
        $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream(
            [IO.MemoryStream]::new($data))
        if ($request.kind -eq 'pdf') { Read-Pages $stream $request.pages }
        else { Read-Picture $stream }
        $answer = @{ body = $text.ToString(); cut = $cut; read = $read.ToArray() }
    }
    catch { $answer = @{ problem = (Get-Problem $_.Exception) } }
    finally { if ($stream) { $stream.Dispose() } }
    Send (ConvertTo-Json $answer -Compress)
    $data = $null
    $stream = $null
    [GC]::Collect()
}
