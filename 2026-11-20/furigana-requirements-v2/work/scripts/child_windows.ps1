# Read-only: list child windows of a given HWND + its window styles, and check whether
# the window has any child HWND at all (custom-drawn windows usually have none).
param([Parameter(Mandatory=$true)][string]$Hwnd)

$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -TypeDefinition @"
using System;
using System.Text;
using System.Text.RegularExpressions;
using System.Collections.Generic;
using System.Runtime.InteropServices;
public class W32b {
    public delegate bool EnumChildProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr hWnd, EnumChildProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr hWnd, StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern int GetClassName(IntPtr hWnd, StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr hWnd, int nIndex);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);
    public static List<string> Children(IntPtr h) {
        var list = new List<string>();
        EnumChildWindows(h, (c, l) => {
            var t = new StringBuilder(512); var k = new StringBuilder(512);
            GetWindowText(c, t, 512); GetClassName(c, k, 512);
            int style = GetWindowLong(c, -16);
            int ex = GetWindowLong(c, -20);
            list.Add(String.Format("0x{0:X} class='{1}' text='{2}' style=0x{3:X8} exstyle=0x{4:X8}", (long)c, k, t, style, ex));
            return true;
        }, IntPtr.Zero);
        return list;
    }
    public static string Style(IntPtr h) {
        return String.Format("style=0x{0:X8} exstyle=0x{1:X8} owner=0x{2:X}", GetWindowLong(h,-16), GetWindowLong(h,-20), (long)GetWindow(h, 4));
    }
}
"@

$h = [IntPtr][Int64]$Hwnd
Write-Output "=== window style ==="
Write-Output ([W32b]::Style($h))
Write-Output ""
Write-Output "=== child windows ==="
$kids = [W32b]::Children($h)
Write-Output "child count = $($kids.Count)"
foreach ($k in $kids) { Write-Output $k }
