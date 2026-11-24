$ErrorActionPreference = 'Stop'
$stage = Split-Path $PSScriptRoot -Parent
$apiPath = Join-Path $stage 'apps/setup/pythia-hub-api.json'
$meta = Get-Content -Raw -LiteralPath $apiPath | ConvertFrom-Json
if ($meta.cardData.license -ne 'apache-2.0') { throw 'Model license mismatch' }
$rev = $meta.sha
$modelDir = Join-Path $stage "apps/models/pythia-14m/$rev"
New-Item -ItemType Directory -Force -Path $modelDir | Out-Null
$records = [System.Collections.Generic.List[object]]::new()
function Get-PublicAsset($url, $path, $expected, $algorithm) {
    $start = [DateTimeOffset]::Now.ToString('o')
    if (-not (Test-Path -LiteralPath $path)) { Invoke-WebRequest -Uri $url -OutFile $path -TimeoutSec 120 }
    $sha = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($expected) {
        $check = (Get-FileHash -LiteralPath $path -Algorithm $algorithm).Hash.ToLowerInvariant()
        if ($check -ne $expected) { throw "Asset hash mismatch: $path" }
    }
    $records.Add([ordered]@{url=$url;path=$path;bytes=(Get-Item -LiteralPath $path).Length;sha256=$sha;expected=$expected;expected_algorithm=$algorithm;start=$start;end=[DateTimeOffset]::Now.ToString('o')})
    $records | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $stage 'apps/setup/windows-public-assets.json') -Encoding utf8
    Write-Output "Verified $([IO.Path]::GetFileName($path))"
}
$required = @('config.json','tokenizer.json','tokenizer_config.json','special_tokens_map.json','model.safetensors','README.md')
foreach ($name in $required) {
    $entry = $meta.siblings | Where-Object rfilename -EQ $name
    if (-not $entry) { throw "Missing asset $name" }
    Get-PublicAsset "https://huggingface.co/EleutherAI/pythia-14m/resolve/$rev/$name" (Join-Path $modelDir $name) $entry.lfs.sha256 'SHA256'
}
$dataDir = Join-Path $stage 'apps/data/mnist'
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
$source = Join-Path $stage 'apps/setup/torchvision-mnist-v0.24.0.py'
Get-PublicAsset 'https://raw.githubusercontent.com/pytorch/vision/v0.24.0/torchvision/datasets/mnist.py' $source $null 'SHA256'
$sourceText = Get-Content -Raw -LiteralPath $source
$md5s = [ordered]@{'train-images-idx3-ubyte.gz'='f68b3c2dcbeaaa9fbdd348bbdeb94873';'train-labels-idx1-ubyte.gz'='d53e105ee54ea40749a09fcbcd1e9432';'t10k-images-idx3-ubyte.gz'='9fb629c4189551a2d022fa330f9573f3';'t10k-labels-idx1-ubyte.gz'='ec29112dd5afa0611ce80d1b7f02629c'}
foreach ($name in $md5s.Keys) {
    if (-not $sourceText.Contains($md5s[$name])) { throw 'Official source checksum mismatch' }
    Get-PublicAsset "https://ossci-datasets.s3.amazonaws.com/mnist/$name" (Join-Path $dataDir $name) $md5s[$name] 'MD5'
}
Write-Output 'PUBLIC_ASSETS_PASS'
