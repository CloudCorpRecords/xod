"""Offline label location for controls painted into a Windows browser canvas."""
import asyncio
import json
import os
import re
import subprocess
import sys

# Use the inbox Windows PowerShell WinRT bridge. No page text or image is placed
# in a command, on disk, or in logs. Only the numeric match crosses back.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.DataWriter, Windows.Foundation, ContentType=WindowsRuntime]
$await = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Length -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
} | Select-Object -First 1
function Wait-WinOperation($operation, $type) {
    $task = $await.MakeGenericMethod($type).Invoke($null, @($operation))
    $task.GetAwaiter().GetResult()
}
$target = [Console]::ReadLine() | ConvertFrom-Json
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (!$engine) { exit 2 }
$stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
$writer = [Windows.Storage.Streams.DataWriter]::new($stream)
$writer.WriteBytes([Convert]::FromBase64String([Console]::ReadLine()))
$null = Wait-WinOperation $writer.StoreAsync() ([uint32])
$stream.Seek(0)
$decoder = Wait-WinOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Wait-WinOperation $decoder.GetSoftwareBitmapAsync() ([Windows.Graphics.Imaging.SoftwareBitmap])
$result = Wait-WinOperation $engine.RecognizeAsync($bitmap) ([Windows.Media.Ocr.OcrResult])
$found = @($result.Lines | Where-Object {
    [string]::Equals(($_.Text.Trim() -replace '\s+', ' '), $target, [StringComparison]::OrdinalIgnoreCase)
})
if ($found.Count -ne 1) { exit 0 }
$rects = $found[0].Words | ForEach-Object { $_.BoundingRect }
$x0 = ($rects | Measure-Object X -Minimum).Minimum
$y0 = ($rects | Measure-Object Y -Minimum).Minimum
$x1 = ($rects | ForEach-Object { $_.X + $_.Width } | Measure-Object -Maximum).Maximum
$y1 = ($rects | ForEach-Object { $_.Y + $_.Height } | Measure-Object -Maximum).Maximum
@($x0,$y0,$x1,$y1) | ConvertTo-Json -Compress
"""


def eligible(label):
    return (sys.platform == "win32" and isinstance(label, str)
            and 3 <= len(label.strip()) <= 80 and any(ch.isalpha() for ch in label)
            and re.fullmatch(r"[\w '’&-]+", label.strip()) is not None)


def _recognize(label, png):
    exe = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    output = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
                            input=(json.dumps(" ".join(label.split())) + "\n" + png + "\n").encode("ascii"),
                            capture_output=True, timeout=6, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    return json.loads(output.stdout) if output.stdout.strip() else None


async def locate(label, image):
    if not eligible(label) or not image.startswith("data:image/png;base64,"):
        return None
    box = await asyncio.to_thread(_recognize, label, image.split(",", 1)[1])
    if not box:
        return None
    left, top, right, bottom = box
    if right > left and bottom > top:
        return left, top, right, bottom
