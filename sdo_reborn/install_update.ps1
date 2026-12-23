$ErrorActionPreference = 'Stop'

function Start-Osek([string]$path, [string]$directory) {
    $options = @{FilePath=$path; WorkingDirectory=$directory; PassThru=$true}
    if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) {
        $options['WindowStyle'] = 'Normal'
    }
    Start-Process @options
}

function Stop-NewTree($process) {
    if (!$process -or $process.HasExited) { return }
    # The outer launcher owns the OSEK-App.exe/WebView2 children. Killing just
    # the outer PID leaves those children holding the replacement DLLs.
    if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) {
        $taskkill = Join-Path ([Environment]::SystemDirectory) 'taskkill.exe'
        & $taskkill /PID $process.Id /T /F | Out-Null
        if ($LASTEXITCODE -ne 0 -and !$process.HasExited) { throw 'Could not stop the new application tree.' }
    } else {
        $process.Kill($true)
    }
    if (!$process.WaitForExit(10000)) { throw 'The updated process could not be stopped.' }
}

function Move-Back([string]$source, [string]$destination, [bool]$folder) {
    # Detached web processes/endpoint protection may release handles shortly
    # after termination. Never delete or overwrite the backup to resolve this.
    $until = [DateTime]::UtcNow.AddSeconds(6)
    while ($true) {
        try {
            if ($folder) { [IO.Directory]::Move($source, $destination) }
            else { [IO.File]::Move($source, $destination) }
            return
        } catch [IO.IOException] {
            if ([DateTime]::UtcNow -ge $until) { throw }
            Start-Sleep -Milliseconds 200
        } catch [UnauthorizedAccessException] {
            if ([DateTime]::UtcNow -ge $until) { throw }
            Start-Sleep -Milliseconds 200
        }
    }
}
$exe = [IO.Path]::GetFullPath($env:OSEK_UPDATE_EXE)
$install = [IO.Path]::GetDirectoryName($exe)
$stage = [IO.Path]::GetFullPath($env:OSEK_UPDATE_STAGE)
if ([IO.Path]::GetDirectoryName($stage) -ne $install -or
    ![IO.Path]::GetFileName($stage).StartsWith('.osek-update-') -or
    ![IO.Directory]::Exists($stage)) { exit 1 }

$source = Join-Path $stage 'ОСЭК-Remastered'
$newExe = Join-Path $source 'ОСЭК-Remastered.exe'
$newInternal = Join-Path $source '_internal'
$internal = Join-Path $install '_internal'
$backupExe = Join-Path $stage 'previous.exe'
$backupInternal = Join-Path $stage 'previous-internal'
$ready = Join-Path $stage 'ready'
$oldPid = [int]$env:OSEK_UPDATE_PID
$launched = $null
$parentExited = $false
$cleanup = $false
try {
    if (![IO.File]::Exists($exe) -or ![IO.Directory]::Exists($internal) -or
        ![IO.File]::Exists($newExe) -or ![IO.Directory]::Exists($newInternal)) {
        throw 'Required update files are missing.'
    }
    $parent = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
    [IO.File]::WriteAllText((Join-Path $stage 'installer-ready'), '')
    if ($parent -and !$parent.WaitForExit(45000)) { throw 'The application did not exit.' }
    $parentExited = $true
    $other = Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($exe)) -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $exe }
    if ($other) { throw 'Another instance is running from this directory.' }

    [IO.File]::Move($exe, $backupExe)
    [IO.Directory]::Move($internal, $backupInternal)
    [IO.Directory]::Move($newInternal, $internal)
    [IO.File]::Move($newExe, $exe)

    try {
        $env:OSEK_UPDATE_READY = $ready
        $launched = Start-Osek $exe $install
    } finally {
        Remove-Item Env:OSEK_UPDATE_READY -ErrorAction SilentlyContinue
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    while (![IO.File]::Exists($ready)) {
        if ($launched.HasExited -or [DateTime]::UtcNow -ge $deadline) { throw 'The updated interface did not start.' }
        Start-Sleep -Milliseconds 300
    }
    if ($launched.HasExited) { throw 'The updated process exited at startup.' }
    $cleanup = $true
} catch {
    $failure = $_.Exception.Message
    try {
        Stop-NewTree $launched
        if ([IO.File]::Exists($backupExe)) {
            if ([IO.File]::Exists($exe)) { Move-Back $exe $newExe $false }
            if ([IO.Directory]::Exists($backupInternal)) {
                if ([IO.Directory]::Exists($internal)) { Move-Back $internal $newInternal $true }
                Move-Back $backupInternal $internal $true
            }
            Move-Back $backupExe $exe $false
        }
        [IO.File]::WriteAllText($env:OSEK_UPDATE_ERROR, 'Обновление не завершилось. Прежняя версия сохранена.')
        if ($parentExited -and !(Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension($exe)) -ErrorAction SilentlyContinue |
                       Where-Object { $_.Path -eq $exe })) {
            Start-Osek $exe $install | Out-Null
        }
        $cleanup = $true
    } catch {
        [IO.File]::WriteAllText($env:OSEK_UPDATE_ERROR, "Не удалось восстановить приложение. Резервная копия находится в $stage")
    }
    [IO.File]::AppendAllText($env:OSEK_UPDATE_ERROR + '.log', $failure + [Environment]::NewLine)
} finally {
    if ($cleanup -and [IO.Directory]::GetParent($stage).FullName -eq $install) {
        try { [IO.Directory]::Delete($stage, $true) } catch {}
    }
}

