param([Parameter(Mandatory=$true)][ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$BatchName,
      [Parameter(Mandatory=$true)][string]$HostGuardDirectory)
$ErrorActionPreference='Stop'
$utf8=[System.Text.UTF8Encoding]::new($false)
$batchRoot=Join-Path $PSScriptRoot $BatchName
if(Test-Path -LiteralPath $batchRoot){throw 'New negative batch root required'}
function Wsl-Path([string]$path){
    $absolute=[System.IO.Path]::GetFullPath($path)
    if($absolute -notmatch '^([A-Za-z]):\\(.*)$'){throw 'Expected drive path'}
    return '/mnt/'+$Matches[1].ToLowerInvariant()+'/'+$Matches[2].Replace('\','/')
}
$mount=Wsl-Path $PSScriptRoot
$guard=Wsl-Path (Resolve-Path -LiteralPath $HostGuardDirectory).Path
$build=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'build-bounded-01/build-manifest.json') -Raw|ConvertFrom-Json
if($build.status -ne 'PASS'){throw 'Build prerequisites failed'}
$files=[ordered]@{}
foreach($name in @('e3_negative_case_v2.py','e3e4_worker_v2.py','e3_local_case_v2.py','e3_independent_checker.py','build-bounded-01/build-manifest.json','core-bounded-source-review/source-manifest.json','run_e3_negatives.ps1')){
    $files[$name]=(Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant()
}
$rows=@('default-off','wrong-generation','held-replay')|ForEach-Object {[ordered]@{fault=$_;root_name="resume-$BatchName-$_";status='UNEXECUTED'}}
New-Item -ItemType Directory -Path $batchRoot|Out-Null
$design=[ordered]@{schema='e3-three-negative-regressions-v1';planned=3;frozen_files=$files;rows=$rows;
  scope='Expected refusal is recorded separately from deliberate positive-controller abort. Never counted in E3 successful migration or reference denominators.';
  stop_rule='Stop at first unexpected result or failed owned cleanup.'}
[System.IO.File]::WriteAllText((Join-Path $batchRoot 'design.json'),($design|ConvertTo-Json -Depth 15),$utf8)
function Save-Progress{
    $progress=[ordered]@{planned=3;passed=@($rows|Where-Object {$_.status -eq 'PASS'}).Count;failed=@($rows|Where-Object {$_.status -eq 'FAIL'}).Count;rows=$rows}
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'progress.json'),($progress|ConvertTo-Json -Depth 20),$utf8)
}
Save-Progress
try{
    foreach($row in $rows){
        foreach($name in $files.Keys){if((Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $files[$name]){throw "Frozen input changed: $name"}}
        Start-Sleep -Seconds 15
        $deadline=[DateTimeOffset]::UtcNow.AddSeconds(120)
        do{
            $free=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
            if($free -ge 4294967296 -or [DateTimeOffset]::UtcNow -ge $deadline){break}
            Start-Sleep -Seconds 5
        }while($true)
        if($free -lt 4294967296){throw 'Insufficient starting host memory'}
        $row.status='RUNNING';$row['started_at']=[DateTimeOffset]::Now.ToString('o');Save-Progress
        $arguments=@('-d','Ubuntu-22.04','-u','biubiu','--','env','PYTHONDONTWRITEBYTECODE=1','/home/biubiu/nixie-test-venv/bin/python','-B',"$mount/e3_negative_case_v2.py",'--fault',$row.fault,'--root',('/home/biubiu/nixie-experiments/'+$row.root_name),'--repo',$build.source_root,'--build-manifest',"$mount/build-bounded-01/build-manifest.json",'--host-guard-dir',$guard)
        $row['argv']=@('wsl.exe')+$arguments;Save-Progress
        Write-Output "E3_NEGATIVE_START $($row.fault)"
        & wsl.exe @arguments *> (Join-Path $batchRoot ($row.fault+'.log'))
        $row['exit_code']=$LASTEXITCODE;$row['finished_at']=[DateTimeOffset]::Now.ToString('o')
        $caseRoot=Join-Path $PSScriptRoot $row.root_name
        $validation=Get-Content -LiteralPath (Join-Path $caseRoot 'negative-validation.json') -Raw|ConvertFrom-Json
        $completion=Get-Content -LiteralPath (Join-Path $caseRoot 'completion.json') -Raw|ConvertFrom-Json
        $row['negative_status']=$validation.status;$row['cleanup_status']=$completion.cleanup.status
        $row['negative_validation_sha256']=(Get-FileHash -LiteralPath (Join-Path $caseRoot 'negative-validation.json') -Algorithm SHA256).Hash.ToLowerInvariant()
        $row.status=if($row.exit_code -eq 0 -and $validation.status -eq 'PASS' -and $completion.cleanup.status -eq 'PASS'){'PASS'}else{'FAIL'}
        Save-Progress;Write-Output "E3_NEGATIVE_RESULT $($row.fault) $($row.status)"
        if($row.status -ne 'PASS'){break}
    }
}catch{
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'orchestrator-error.txt'),$_.ToString(),$utf8)
    Write-Output "E3_NEGATIVE_ERROR $_"
}finally{Save-Progress}
