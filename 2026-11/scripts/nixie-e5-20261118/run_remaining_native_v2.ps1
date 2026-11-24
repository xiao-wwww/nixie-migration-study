param([string]$GuardName='host-guard-native-03')
$ErrorActionPreference='Stop'
$env:PYTHONDONTWRITEBYTECODE='1'
$e5Root=$PSScriptRoot
$pythonExe='C:/Program Files/WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1116-1210-0_26.1116.1210.0_x64__3k8sg7r9htsxt/dependencies/python/python.exe'
$wslRoot='/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e5-20261118'
$manifestPath=Join-Path $e5Root 'native-remaining-inputs-v2.json'
$manifest=Get-Content -Raw -LiteralPath $manifestPath|ConvertFrom-Json
foreach($entry in $manifest.files.PSObject.Properties){
    $observed=(Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $e5Root $entry.Name)).Hash.ToLowerInvariant()
    if($observed -ne $entry.Value){throw "Frozen input mismatch: $($entry.Name)"}
}
$progressPath=Join-Path $e5Root 'native-remaining-progress-v2.json'
if(Test-Path -LiteralPath $progressPath){throw 'Fresh batch required; existing progress is preserved.'}
$receipts=[System.Collections.Generic.List[object]]::new()
function Save-Progress([string]$State){
    $record=[ordered]@{schema='e5-remaining-native-batch-v2';status=$State;manifest_sha256=(Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant();planned=5;records=@($receipts.ToArray());updated_at=[DateTimeOffset]::Now.ToString('o')}
    $tmp=$progressPath+'.tmp'
    [System.IO.File]::WriteAllText($tmp,($record|ConvertTo-Json -Depth 12),[System.Text.UTF8Encoding]::new($false))
    [System.IO.File]::Move($tmp,$progressPath,$true)
}
Save-Progress 'RUNNING'
try{
    foreach($case in $manifest.cases){
        $freeBytes=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
        if($freeBytes -lt 4831838208){throw "Pre-WSL headroom below floor: $freeBytes"}
        $mirror=Join-Path $e5Root $case.root
        if(Test-Path -LiteralPath $mirror){throw "Existing case preserved: $mirror"}
        $started=[DateTimeOffset]::Now.ToString('o')
        & wsl.exe -d Ubuntu-22.04 -u biubiu -- /home/biubiu/nixie-test-venv/bin/python -B ($wslRoot+'/e5_native_case.py') --root ('/home/biubiu/nixie-experiments/'+$case.root) --host-guard-dir ($wslRoot+'/'+$GuardName) --role $case.role --width 4096 --repeat $case.repeat --arrival $case.arrival
        $executionExit=$LASTEXITCODE
        if($executionExit -ne 0){throw "Native execution failed for $($case.root), exit=$executionExit"}
        $auditOutput=Join-Path $mirror 'independent-native-audit-v1.json'
        if(Test-Path -LiteralPath $auditOutput){throw 'Existing audit preserved.'}
        & $pythonExe -B (Join-Path $e5Root 'e5_native_audit.py') $mirror --worker-sha256 $manifest.files.'e5_app_worker.py' --controller-sha256 $manifest.files.'e5_native_case.py' --output $auditOutput
        $auditExit=$LASTEXITCODE
        $report=Get-Content -Raw -LiteralPath $auditOutput|ConvertFrom-Json
        $receipts.Add([ordered]@{root=$case.root;role=$case.role;repeat=$case.repeat;arrival=$case.arrival;started_at=$started;finished_at=[DateTimeOffset]::Now.ToString('o');execution_exit=$executionExit;audit_exit=$auditExit;audit_status=$report.status;reference_eligible=$report.reference_eligible;audit_sha256=(Get-FileHash -LiteralPath $auditOutput -Algorithm SHA256).Hash.ToLowerInvariant()})
        Save-Progress 'RUNNING'
        if($auditExit -ne 0 -or $report.status -ne 'PASS' -or -not $report.reference_eligible){throw "Independent Native audit failed: $($case.root)"}
    }
    Save-Progress 'PASS_ALL_FIVE_REMAINING_INDEPENDENT_REFERENCES'
}catch{
    $receipts.Add([ordered]@{failure=$_.Exception.Message;time=[DateTimeOffset]::Now.ToString('o')})
    Save-Progress 'STOPPED_FAILURE_OR_RESOURCE_GATE'
    throw
}finally{
    $guardPath=Join-Path $e5Root $GuardName
    if(Test-Path -LiteralPath $guardPath){[System.IO.File]::WriteAllText((Join-Path $guardPath 'stop'),'Batch ended',[System.Text.UTF8Encoding]::new($false))}
}
