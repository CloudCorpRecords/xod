# TreeCrashBell - evidence snapshot only.
# Rings when Windows logs a GPU-driver fault (nvlddmkm 153) or an UnrealEditor
# Application Error 1000. It NEVER clicks, kills, relaunches, or shows a window.
# It snapshots evidence into crash-reports\<timestamp>\, appends one line to
# bell.log, and exits. Deciding what to do stays with Tree at a step boundary.
$ErrorActionPreference = 'SilentlyContinue'

$root = (Join-Path $HOME 'tree-ue\crash-reports')
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$dir = Join-Path $root $stamp
$suffix = 1
while (Test-Path $dir) { $suffix++; $dir = Join-Path $root ($stamp + '-' + $suffix) }
New-Item -ItemType Directory -Force -Path $dir | Out-Null

$proj = (Join-Path $HOME 'Documents\Unreal Projects\TreeWorld')
$L = New-Object System.Collections.Generic.List[string]
$L.Add('TreeCrashBell report')
$L.Add('timestamp_local: ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'))

# Most recent matching crash event (either trigger source).
$evN = Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'nvlddmkm'; Id = 153 } -MaxEvents 1
if ($evN) { $L.Add('last_nvlddmkm_153: ' + $evN.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss')) } else { $L.Add('last_nvlddmkm_153: none found') }
$evA = Get-WinEvent -FilterHashtable @{ LogName = 'Application'; ProviderName = 'Application Error'; Id = 1000 } -MaxEvents 20 |
    Where-Object { $_.Message -match 'UnrealEditor\.exe' } | Select-Object -First 1
if ($evA) { $L.Add('last_app_error_1000_unrealeditor: ' + $evA.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss')) } else { $L.Add('last_app_error_1000_unrealeditor: none found') }

# Newest GPU dump + newest UE crash folder.
$dumpName = 'none'
$dumps = Get-ChildItem (Join-Path $proj 'Saved\Logs') -Filter *.nv-gpudmp | Sort-Object LastWriteTime -Descending
if ($dumps) {
    $dumpName = $dumps[0].Name
    $L.Add('newest_nv_gpudmp: ' + $dumps[0].Name + ' | ' + $dumps[0].LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss') + ' | ' + $dumps[0].Length + ' bytes')
} else { $L.Add('newest_nv_gpudmp: none found') }
$cf = Get-ChildItem (Join-Path $proj 'Saved\Crashes') -Directory | Sort-Object LastWriteTime -Descending
if ($cf) { $L.Add('newest_crash_folder: ' + $cf[0].Name + ' | ' + $cf[0].LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')) } else { $L.Add('newest_crash_folder: none found') }

# Editor process state (observe only).
$edState = 'NOT_RUNNING'
$ed = Get-Process UnrealEditor -ErrorAction SilentlyContinue
if ($ed) {
    $edState = 'RUNNING pid=' + $ed.Id
    $L.Add('editor: RUNNING pid=' + $ed.Id + ' responding=' + $ed.Responding + ' started=' + $ed.StartTime.ToString('yyyy-MM-dd HH:mm:ss'))
} else { $L.Add('editor: NOT RUNNING') }
$crc = Get-Process CrashReportClientEditor -ErrorAction SilentlyContinue
if ($crc) { $L.Add('crash_report_client: RUNNING pid=' + $crc.Id) } else { $L.Add('crash_report_client: not running') }

# GPU line.
$nvsmi = 'C:\Windows\System32\nvidia-smi.exe'
if (Test-Path $nvsmi) {
    $gpu = & $nvsmi --query-gpu=name,driver_version,memory.used,memory.total,temperature.gpu,utilization.gpu --format=csv,noheader 2>$null
    $L.Add('gpu: ' + ($gpu -join ' '))
} else { $L.Add('gpu: nvidia-smi not found at System32 path') }

# Desktop screenshot (virtual screen). Runs in the interactive session, so
# this captures the real desktop exactly as the maintainer would see it.
$shotNote = 'screenshot: FAILED'
try {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
    $bmp = New-Object System.Drawing.Bitmap $vs.Width, $vs.Height
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($vs.Left, $vs.Top, 0, 0, $bmp.Size)
    $shotPath = Join-Path $dir 'desktop.png'
    $bmp.Save($shotPath, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose()
    $shotNote = 'screenshot: desktop.png ' + $vs.Width + 'x' + $vs.Height + ' ' + (Get-Item $shotPath).Length + ' bytes'
} catch { $shotNote = 'screenshot: FAILED ' + $_.Exception.Message }
$L.Add($shotNote)

$L | Set-Content (Join-Path $dir 'report.txt')
$bellLine = $stamp + '  dump=' + $dumpName + '  editor=' + $edState + '  report=' + $dir
Add-Content (Join-Path $root 'bell.log') $bellLine
