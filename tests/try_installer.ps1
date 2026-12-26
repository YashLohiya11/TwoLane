# Installs, opens, updates and uninstalls TwoLane for real. Only for computers nobody works on, like those of GitHub.
$ErrorActionPreference = 'Stop'
if ($env:CI -ne 'true') { throw 'This installs and removes TwoLane, with all its settings. It is meant for the computers of GitHub.' }

$setup = 'dist\TwoLane-Setup.exe'
$folder = "$env:LOCALAPPDATA\Programs\TwoLane"
$memory = "$env:APPDATA\TwoLane"
$shortcuts = "$([Environment]::GetFolderPath('Programs'))\TwoLane.lnk", "$([Environment]::GetFolderPath('Desktop'))\TwoLane.lnk"
$quiet = '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'

function Check($what, $isTrue) { if ($isTrue) { "  ok: $what" } else { throw "Not true: $what" } }
function Run($program) { (Start-Process $program $quiet -Wait -PassThru).ExitCode }
function Setting { python -c 'from twolane import windows; print(windows.read())' }
function Listed { Get-ChildItem HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall -ErrorAction SilentlyContinue | Get-ItemProperty | Where-Object DisplayName -Like 'TwoLane*' }
function Open {
    $app = Start-Process "$folder\TwoLane.exe" -PassThru
    foreach ($i in 1..60) { Start-Sleep -Milliseconds 500; $app.Refresh(); if ($app.HasExited -or $app.MainWindowTitle) { break } }
    if ($app.HasExited) { throw 'TwoLane closed again.' }
    $app
}

$before = Setting
'Installing'
Check 'it says it worked' ((Run $setup) -eq 0)
Check 'the app is there' (Test-Path "$folder\TwoLane.exe")
Check 'so are its shortcuts' (-not ($shortcuts | Where-Object { -not (Test-Path $_) }))
$version = python -c 'from twolane import VERSION; print(VERSION)'
Check "Windows lists version $version" ((Listed).DisplayVersion -eq $version)

'While it is open'
$app = Open
Check "it opens, with the title $($app.MainWindowTitle)" ($app.MainWindowTitle -eq "TwoLane $version")
Check 'an update has to wait' ((Run $setup) -ne 0)
Run "$folder\unins000.exe" | Out-Null
$app.Refresh()
Check 'uninstalling too' (-not $app.HasExited -and (Test-Path "$folder\TwoLane.exe") -and (Listed))
$app.CloseMainWindow() | Out-Null
Check 'it closes' ($app.WaitForExit(15000))

'Updating'
Set-Content "$folder\_internal\old.txt" 'from an older version'
New-Item -ItemType Directory -Force $memory | Out-Null
Set-Content "$memory\mine.txt" 'a setting'
Check 'it says it worked' ((Run $setup) -eq 0)
Check 'nothing old is left' (-not (Test-Path "$folder\_internal\old.txt"))
Check 'settings stay' (Test-Path "$memory\mine.txt")
$app = Open
$app.CloseMainWindow() | Out-Null
Check 'it still opens and closes' ($app.WaitForExit(15000))

'Uninstalling after a crash'
python -c 'from twolane import windows; windows.Setting().turn_on("http://127.0.0.1:2626/1.pac")'
Check 'Windows still points to TwoLane' ((Setting) -ne $before)
Run "$folder\unins000.exe" | Out-Null
foreach ($i in 1..40) { if (Test-Path $folder) { Start-Sleep -Milliseconds 500 } }
Check 'the app is gone' (-not (Test-Path $folder))
Check 'so are its shortcuts' (-not ($shortcuts | Where-Object { Test-Path $_ }))
Check 'its settings' (-not (Test-Path $memory))
Check 'and its place in the list of Windows' (-not (Listed))
Check 'the setting of Windows is back' ((Setting) -eq $before)
