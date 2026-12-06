# Read-only UIA probe: dump the accessibility tree of a given HWND.
# ASCII-only source to avoid PowerShell 5 encoding issues.
param(
    [Parameter(Mandatory=$true)][string]$Hwnd
)

$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$h = [IntPtr][Int64]$Hwnd

try {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($h)
} catch {
    Write-Output "FromHandle failed: $($_.Exception.Message)"
    exit 1
}

if ($null -eq $root) {
    Write-Output "FromHandle returned null: no UIA element for this window"
    exit 1
}

function Dump-Element {
    param($el, [int]$depth, [int]$maxDepth)
    if ($depth -gt $maxDepth) { return }

    $pad = "  " * $depth
    $name = ""; $cls = ""; $type = ""; $autoId = ""
    try { $name = $el.Current.Name } catch {}
    try { $cls = $el.Current.ClassName } catch {}
    try { $type = $el.Current.ControlType.ProgrammaticName } catch {}
    try { $autoId = $el.Current.AutomationId } catch {}

    # Probe (read-only) which UIA patterns this element supports
    $patterns = @()
    $dummy = $null
    try { if ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$dummy)) { $patterns += "Text" } } catch {}
    try { if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$dummy)) { $patterns += "Value" } } catch {}
    try { if ($el.TryGetCurrentPattern([System.Windows.Automation.LegacyIAccessiblePattern]::Pattern, [ref]$dummy)) { $patterns += "Legacy" } } catch {}

    $pat = if ($patterns.Count -gt 0) { "[" + ($patterns -join ",") + "]" } else { "" }
    Write-Output ("{0}{1} | Name='{2}' | Class='{3}' | AutoId='{4}' {5}" -f $pad, $type, $name, $cls, $autoId, $pat)

    $walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
    $child = $null
    try { $child = $walker.GetFirstChild($el) } catch {}
    while ($null -ne $child) {
        Dump-Element -el $child -depth ($depth + 1) -maxDepth $maxDepth
        try { $child = $walker.GetNextSibling($child) } catch { break }
    }
}

Write-Output "=== RawView tree (max depth 6) ==="
Dump-Element -el $root -depth 0 -maxDepth 6

Write-Output ""
Write-Output "=== TextPattern on window ==="
$tpObj = $null
if ($root.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$tpObj)) {
    $tp = [System.Windows.Automation.TextPattern]$tpObj
    try {
        $text = $tp.DocumentRange.GetText(2000)
        Write-Output "TextPattern OK, length = $($text.Length)"
        Write-Output "----BEGIN----"
        Write-Output $text
        Write-Output "----END----"
    } catch {
        Write-Output "TextPattern present but GetText failed: $($_.Exception.Message)"
    }
} else {
    Write-Output "No TextPattern on window element"
}

Write-Output ""
Write-Output "=== Window properties ==="
Write-Output ("Name='{0}'  Class='{1}'  ControlType='{2}'  Offscreen={3}" -f $root.Current.Name, $root.Current.ClassName, $root.Current.ControlType.ProgrammaticName, $root.Current.IsOffscreen)
