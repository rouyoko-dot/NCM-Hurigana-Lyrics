# Retry SMTC with detail: list every session AUMID, retry a few times.
$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($op, $t) {
    $m = $asTaskGeneric.MakeGenericMethod($t)
    $task = $m.Invoke($null, @($op))
    if (-not $task.Wait(10000)) { throw "timeout" }
    return $task.Result
}

for ($i = 1; $i -le 3; $i++) {
    Write-Output "--- attempt $i ---"
    $mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
    $sessions = $mgr.GetSessions()
    Write-Output ("session type = {0}" -f $sessions.GetType().FullName)
    Write-Output ("session count = {0}" -f @($sessions).Count)
    foreach ($s in $sessions) {
        Write-Output ("  AUMID = {0}" -f $s.SourceAppUserModelId)
        try {
            $p = Await ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
            Write-Output ("    Title={0} | Artist={1}" -f $p.Title, $p.Artist)
        } catch {}
        try {
            $t = $s.GetTimelineProperties()
            $pb = $s.GetPlaybackInfo()
            Write-Output ("    Position={0} End={1} Status={2}" -f $t.Position, $t.EndTime, $pb.PlaybackStatus)
        } catch {}
    }
    $cur = $mgr.GetCurrentSession()
    Write-Output ("current = {0}" -f $(if ($null -eq $cur) { "none" } else { $cur.SourceAppUserModelId }))
    Start-Sleep -Seconds 2
}
