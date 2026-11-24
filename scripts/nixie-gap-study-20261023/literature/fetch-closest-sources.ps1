$ErrorActionPreference = 'Stop'
$outDir = Join-Path $PSScriptRoot 'primary'
[void][System.IO.Directory]::CreateDirectory($outDir)
$sources = @(
    @{ name = 'nixie-osdi26.pdf'; url = 'https://www.usenix.org/system/files/osdi26-xu-yechen.pdf' },
    @{ name = 'valve-2604.07874v1.html'; url = 'https://arxiv.org/html/2604.07874v1' },
    @{ name = 'molt-2610.05748v1.html'; url = 'https://arxiv.org/html/2610.05748v1' },
    @{ name = 'valve-2604.07874v1.pdf'; url = 'https://arxiv.org/pdf/2604.07874v1' },
    @{ name = 'molt-2610.05748v1.pdf'; url = 'https://arxiv.org/pdf/2610.05748v1' },
    @{ name = 'nixie-upstream-readme.md'; url = 'https://raw.githubusercontent.com/XOR-op/Nixie/main/README.md' },
    @{ name = 'nixie-eval-upstream-readme.md'; url = 'https://raw.githubusercontent.com/XOR-op/nixie-eval/main/README.md' }
)
$manifest = @()
foreach ($src in $sources) {
    $target = Join-Path $outDir $src.name
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $src.url -OutFile $target -TimeoutSec 60
        $manifest += [ordered]@{ file = $src.name; source_url = $src.url; retrieved_at = (Get-Date).ToString('o'); timezone = [System.TimeZoneInfo]::Local.Id; status = 'DOWNLOADED'; bytes = (Get-Item -LiteralPath $target).Length; sha256 = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant() }
    }
    catch {
        $manifest += [ordered]@{ file = $src.name; source_url = $src.url; retrieved_at = (Get-Date).ToString('o'); status = 'DOWNLOAD_FAILED'; error = $_.Exception.Message }
    }
}
$manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'closest-source-manifest.json') -Encoding UTF8
$manifest | Select-Object file,status,bytes,sha256 | Format-Table -AutoSize
