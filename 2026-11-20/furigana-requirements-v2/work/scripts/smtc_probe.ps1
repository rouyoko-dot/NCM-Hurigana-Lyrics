# Read-only SMTC probe: list media sessions and dump what each exposes.
# SMTC = System Media Transport Controls, the Win10 API behind the volume-flyout media card.
$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Runtime.WindowsRuntime

$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($op, $resultType) {
    $m = $asTaskGeneric.MakeGenericMethod($resultType)
    $t = $m.Invoke($null, @($op))
    if (-not $t.Wait(8000)) { throw "timeout waiting for WinRT async op" }
    return $t.Result
}

Write-Output "=== Requesting session manager ==="
try {
    $mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
} catch {
    Write-Output "FAILED: $($_.Exception.Message)"
    Write-Output "Inner: $($_.Exception.InnerException)"
    exit 1
}
Write-Output "manager acquired OK"

$sessions = $mgr.GetSessions()
Write-Output "session count = $($sessions.Count)"
Write-Output ""

$idx = 0
foreach ($s in $sessions) {
    $idx++
    Write-Output "--- session #$idx ---"
    Write-Output "SourceAppUserModelId = $($s.SourceAppUserModelId)"

    try {
        $props = Await ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
        Write-Output "Title      = $($props.Title)"
        Write-Output "Artist     = $($props.Artist)"
        Write-Output "AlbumTitle = $($props.AlbumTitle)"
        Write-Output "TrackNumber= $($props.TrackNumber)"
    } catch {
        Write-Output "media properties FAILED: $($_.Exception.Message)"
    }

    try {
        $tl = $s.GetTimelineProperties()
        Write-Output "Position   = $($tl.Position)  (Start=$($tl.StartTime) End=$($tl.EndTime))"
    } catch {
        Write-Output "timeline FAILED: $($_.Exception.Message)"
    }

    try {
        $pb = $s.GetPlaybackInfo()
        Write-Output "Status     = $($pb.PlaybackStatus)  Rate=$($pb.PlaybackRate)"
    } catch {
        Write-Output "playback info FAILED: $($_.Exception.Message)"
    }

    try {
        $ctrl = $s.GetPlaybackControls()
        Write-Output "CanSeek    = $($ctrl.IsPlaybackPositionEnabled)"
    } catch {}

    Write-Output ""
}

$cur = $mgr.GetCurrentSession()
if ($null -ne $cur) {
    Write-Output "=== Current session ==="
    Write-Output "App = $($cur.SourceAppUserModelId)"
    try {
        $p2 = Await ($cur.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
        Write-Output "Title = $($p2.Title) / Artist = $($p2.Artist)"
    } catch {}
} else {
    Write-Output "=== No current session ==="
}
