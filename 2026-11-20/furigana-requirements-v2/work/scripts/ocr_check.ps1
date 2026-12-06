# Read-only: list OCR recognizer languages available on this machine.
$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]

Write-Output "=== OcrEngine.AvailableRecognizerLanguages ==="
try {
    $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
    Write-Output "count = $($langs.Count)"
    foreach ($l in $langs) {
        Write-Output ("  {0}  ({1})" -f $l.LanguageTag, $l.DisplayName)
    }
    $hasJa = $false
    foreach ($l in $langs) { if ($l.LanguageTag -like "ja*") { $hasJa = $true } }
    Write-Output "Japanese OCR available = $hasJa"
} catch {
    Write-Output "FAILED: $($_.Exception.Message)"
}

Write-Output ""
Write-Output "=== MaxImageDimension ==="
try { Write-Output ([Windows.Media.Ocr.OcrEngine]::MaxImageDimension) } catch {}

Write-Output ""
Write-Output "=== Installed user languages ==="
Get-WinUserLanguageList | ForEach-Object { Write-Output ("  {0}  (installed={1})" -f $_.LanguageTag, $_.Autonym) }
