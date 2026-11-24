param([Parameter(Mandatory=$true)][string]$InputPath,
      [Parameter(Mandatory=$true)][string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$nixieInput = (Resolve-Path -LiteralPath $InputPath).Path
$nixieOutput = [IO.Path]::GetFullPath($OutputDirectory)
[IO.Directory]::CreateDirectory($nixieOutput) | Out-Null
$nixiePdf = Join-Path $nixieOutput 'human-report.pdf'
$nixieWord = $null
$nixieDoc = $null
$nixieOwned = $false
try {
    # CoCreate a new automation instance; never attach through GetActiveObject.
    $nixieWord = New-Object -ComObject Word.Application
    if ($nixieWord.Documents.Count -ne 0) {
        throw 'Refusing to operate an application instance containing existing documents'
    }
    $nixieOwned = $true
    $nixieWord.Visible = $false
    $nixieWord.DisplayAlerts = 0
    $nixieWord.AutomationSecurity = 3
    $nixieDoc = $nixieWord.Documents.Open($nixieInput, $false, $true, $false)
    $nixieDoc.Repaginate()
    $nixiePages = $nixieDoc.ComputeStatistics(2)
    $nixieDoc.ExportAsFixedFormat($nixiePdf, 17)
    $nixieReceipt = [ordered]@{
        status='PASS'; renderer=$nixieWord.Name; version=$nixieWord.Version
        application_path=$nixieWord.Path; input=$nixieInput; pdf=$nixiePdf
        pages=$nixiePages; source_read_only=$true
        reason='Bundled Windows runtime has no LibreOffice. Canonical renderer failure was recorded; Microsoft Word export is used for actual document layout QA.'
    }
    $nixieReceipt | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $nixieOutput 'render-receipt.json') -Encoding utf8
    $nixieReceipt | ConvertTo-Json
} finally {
    if ($null -ne $nixieDoc) {
        $nixieDoc.Close(0)
        [Runtime.InteropServices.Marshal]::FinalReleaseComObject($nixieDoc) | Out-Null
    }
    if ($null -ne $nixieWord) {
        if ($nixieOwned) { $nixieWord.Quit(0) }
        [Runtime.InteropServices.Marshal]::FinalReleaseComObject($nixieWord) | Out-Null
    }
}
