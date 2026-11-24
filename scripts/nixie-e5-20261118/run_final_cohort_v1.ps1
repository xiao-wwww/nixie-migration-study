param(
    [Parameter(Mandatory=$true)][string]$LaunchFile,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-f0-9]{64}$')][string]$LaunchSha256
)
$ErrorActionPreference='Stop'
$e5Local=$PSScriptRoot
$e5Wsl='/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e5-20261118'
$launchPath=(Resolve-Path -LiteralPath $LaunchFile).Path
if((Get-FileHash -LiteralPath $launchPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $LaunchSha256){throw 'Launch manifest changed'}
$launch=Get-Content -LiteralPath $launchPath -Raw | ConvertFrom-Json
if($launch.schema -ne 'e5-explicit-launch-v1'){throw 'Invalid launch manifest'}
if($launch.case_name -notmatch '^e5-cohort-[a-z0-9-]+$'){throw 'Invalid case name'}
if($launch.phase -notin @('cpu_preload','pilot','formal')){throw 'Invalid phase'}
if($launch.strategy -notin @('wait','global','local') -or $launch.arrival -notin @('steady','burst') -or $launch.repeat -notin @(1,2,3)){throw 'Invalid cell'}
if(Test-Path -LiteralPath (Join-Path $e5Local $launch.case_name)){throw 'Existing case preserved'}
foreach($entry in $launch.bindings.PSObject.Properties){
    $record=$entry.Value
    if($record.file -notmatch '^[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*$' -or $record.file.Contains('..')){throw 'Binding path must stay within E5'}
    if((Get-FileHash -LiteralPath (Join-Path $e5Local $record.file) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $record.sha256){throw ('Frozen binding differs: '+$entry.Name)}
}
$bound=$launch.bindings
$freeze=Get-Content -LiteralPath (Join-Path $e5Local $bound.input_freeze.file) -Raw | ConvertFrom-Json
if($freeze.profile_sha256 -ne $bound.profile.sha256 -or $freeze.script_sha256.controller -ne $bound.controller.sha256){throw 'Input ledger mismatch'}
if($launch.phase -ne 'cpu_preload' -and $freeze.preload_gate_sha256 -ne $bound.preload_gate.sha256){throw 'Preload gate differs'}
$outerLog=Join-Path $e5Local ($launch.case_name+'-outer-launch-v1.jsonl')
if(Test-Path -LiteralPath $outerLog){throw 'Existing launch history preserved'}
$outerDeadline=[DateTimeOffset]::UtcNow.AddSeconds(120)
do{
    $freeBytes=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
    Add-Content -LiteralPath $outerLog -Value (([ordered]@{time=[DateTimeOffset]::Now.ToString('o');available_bytes=$freeBytes;minimum_bytes=4831838208;case_started=$false;launch_sha256=$LaunchSha256})|ConvertTo-Json -Compress)
    if($freeBytes -ge 4831838208){break}
    Start-Sleep -Seconds 2
}while([DateTimeOffset]::UtcNow -lt $outerDeadline)
if($freeBytes -lt 4831838208){throw ('Pre-WSL floor not met: '+$freeBytes)}
$caseArgs=@('-B',($e5Wsl+'/'+$bound.controller.file),'--root',('/home/biubiu/nixie-experiments/'+$launch.case_name),'--repo','/home/biubiu/nixie-experiments/e5-isolated-source-20261118-01','--build-manifest',($e5Wsl+'/'+$bound.build_manifest.file),'--source-manifest',($e5Wsl+'/'+$bound.source_manifest.file),'--host-guard-dir',($e5Wsl+'/'+$launch.host_guard_dir),'--profile',($e5Wsl+'/'+$bound.profile.file),'--input-freeze',($e5Wsl+'/'+$bound.input_freeze.file),'--phase',$launch.phase,'--strategy',$launch.strategy,'--arrival',$launch.arrival,'--repeat',[string]$launch.repeat)
if($launch.phase -ne 'cpu_preload'){$caseArgs+=@('--preload-gate',($e5Wsl+'/'+$bound.preload_gate.file))}
if($launch.phase -eq 'formal'){
    $caseArgs+=@('--formal-manifest',($e5Wsl+'/'+$bound.formal_manifest.file),'--formal-gates',($e5Wsl+'/'+$bound.formal_gates.file),'--formal-case-id',$launch.formal_case_id,'--execution-ledger',($e5Wsl+'/'+$launch.execution_ledger))
}
Add-Content -LiteralPath $outerLog -Value (([ordered]@{time=[DateTimeOffset]::Now.ToString('o');launch_called=$true;case=$launch.case_name;runner_sha256=(Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant();arguments=$caseArgs})|ConvertTo-Json -Compress)
& wsl.exe -d Ubuntu-22.04 -u biubiu -- /home/biubiu/nixie-test-venv/bin/python @caseArgs
$controllerExit=$LASTEXITCODE
Add-Content -LiteralPath $outerLog -Value (([ordered]@{time=[DateTimeOffset]::Now.ToString('o');controller_exit_code=$controllerExit;case=$launch.case_name})|ConvertTo-Json -Compress)
if($controllerExit -ne 0){throw ('Cohort controller exited '+$controllerExit)}
