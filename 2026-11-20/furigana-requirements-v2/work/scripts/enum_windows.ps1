# 枚举所有顶层窗口（含不可见窗口），用于定位网易云"桌面歌词"窗口
# 只做只读枚举，不修改任何程序

Add-Type -TypeDefinition @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public class W32 {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    [DllImport("user32.dll")] public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern int GetWindowLong(IntPtr hWnd, int nIndex);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
"@

$results = New-Object System.Collections.ArrayList

$callback = {
    param($hWnd, $lParam)
    $sbTitle = New-Object System.Text.StringBuilder 512
    $sbClass = New-Object System.Text.StringBuilder 512
    [void][W32]::GetWindowText($hWnd, $sbTitle, 512)
    [void][W32]::GetClassName($hWnd, $sbClass, 512)
    $pid2 = 0
    [void][W32]::GetWindowThreadProcessId($hWnd, [ref]$pid2)
    $procName = ""
    try { $procName = (Get-Process -Id $pid2 -ErrorAction Stop).ProcessName } catch { $procName = "?" }
    $rect = New-Object W32+RECT
    [void][W32]::GetWindowRect($hWnd, [ref]$rect)
    $ex = [W32]::GetWindowLong($hWnd, -20)  # GWL_EXSTYLE
    $w = $rect.Right - $rect.Left
    $h = $rect.Bottom - $rect.Top
    [void]$results.Add([PSCustomObject]@{
        HWND     = ("0x{0:X}" -f [int64]$hWnd)
        PID      = $pid2
        Process  = $procName
        Class    = $sbClass.ToString()
        Title    = $sbTitle.ToString()
        Visible  = [W32]::IsWindowVisible($hWnd)
        W        = $w
        H        = $h
        Layered  = [bool]($ex -band 0x80000)      # WS_EX_LAYERED
        Topmost  = [bool]($ex -band 0x8)          # WS_EX_TOPMOST
        Transparent = [bool]($ex -band 0x20)      # WS_EX_TRANSPARENT（点击穿透）
        ToolWindow  = [bool]($ex -band 0x80)      # WS_EX_TOOLWINDOW
        NoActivate  = [bool]($ex -band 0x08000000)# WS_EX_NOACTIVATE
    })
    return $true
}

[void][W32]::EnumWindows($callback, [IntPtr]::Zero)

Write-Output "=== 全部属于 cloudmusic 的窗口 ==="
$results | Where-Object { $_.Process -like "cloudmusic*" } | Format-Table -AutoSize
Write-Output ""
Write-Output "=== 尺寸较小且可能是歌词窗的窗口（<=900x400）==="
$results | Where-Object { $_.W -gt 0 -and $_.W -le 900 -and $_.H -gt 0 -and $_.H -le 400 } | Format-Table -AutoSize
