param([Parameter(Mandatory=$true)][string]$DocumentPath,[Parameter(Mandatory=$true)][string]$PdfPath)
$ErrorActionPreference = 'Stop'
$reportInput = (Resolve-Path -LiteralPath $DocumentPath).Path
$reportPdf = [System.IO.Path]::GetFullPath($PdfPath)
$reportWord = $null
$reportDoc = $null
try {
    $reportWord = New-Object -ComObject Word.Application
    $reportWord.Visible = $false
    $reportWord.DisplayAlerts = 0
    $reportWord.AutomationSecurity = 3
    $reportDoc = $reportWord.Documents.Open($reportInput, $false, $true, $false)
    $reportDoc.Repaginate()
    $reportPages = $reportDoc.ComputeStatistics(2)
    $reportDoc.ExportAsFixedFormat($reportPdf, 17)
    Write-Output ('Word rendered pages: ' + $reportPages)
    Write-Output ('QA PDF: ' + $reportPdf)
} finally {
    if ($null -ne $reportDoc) {
        $reportDoc.Close(0)
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($reportDoc)
    }
    if ($null -ne $reportWord) {
        $reportWord.Quit()
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($reportWord)
    }
}
