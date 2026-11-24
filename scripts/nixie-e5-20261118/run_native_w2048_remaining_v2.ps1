param([string]$GuardName='host-guard-cohort-02')
$ErrorActionPreference='Stop'
$env:PYTHONDONTWRITEBYTECODE='1'
$e5Root=$PSScriptRoot
$pythonExe='C:/Program Files/WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1116-1210-0_26.1116.1210.0_x64__3k8sg7r9htsxt/dependencies/python/python.exe'
$wslRoot='/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e5-20261118'
$manifestPath=Join-Path $e5Root 'native-w2048-remaining-inputs-v2.json'
$manifest=Get-Content -Raw -LiteralPath $manifestPath|ConvertFrom-Json
foreach($entry in $manifest.files.PSObject.Properties){
    $observed=(Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $e5Root $entry.Name)).Hash.ToLowerInvariant()
    if($observed -ne $entry.Value){throw "Frozen input mismatch: $($entry.Name)"}
}
$progressPath=Join-Path $e5Root 'native-w2048-remaining-progress-v2.json'
if(Test-Path -LiteralPath $progressPath){throw 'Fresh batch required; existing progress is preserved.'}
$receipts=[System.Collections.Generic.List[object]]::new()
function Save-Progress([string]$State){
    $record=[ordered]@{schema='e5-native-w2048-remaining-batch-v2';status=$State;manifest_sha256=(Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant();planned=$manifest.cases.Count;records=@($receipts.ToArray());updated_at=[DateTimeOffset]::Now.ToString('o')}
    $tmp=$progressPath+'.tmp'
    [System.IO.File]::WriteAllText($tmp,($record|ConvertTo-Json -Depth 12),[System.Text.UTF8Encoding]::new($false))
    [System.IO.File]::Move($tmp,$progressPath,$true)
}
Save-Progress 'RUNNING'
$activeCase=$null
try{
    foreach($case in $manifest.cases){
        $activeCase=$case.root
        $freeBytes=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
        $outerDeadline=[DateTimeOffset]::UtcNow.AddSeconds(120)
        while($freeBytes -lt 4831838208 -and [DateTimeOffset]::UtcNow -lt $outerDeadline){
            $outerRow=[ordered]@{root=$case.root;time=[DateTimeOffset]::Now.ToString('o');available_bytes=$freeBytes;minimum_bytes=4831838208;case_started=$false}
            Add-Content -LiteralPath (Join-Path $e5Root 'native-w2048-remaining-outer-waits-v2.jsonl') -Value ($outerRow|ConvertTo-Json -Compress)
            Start-Sleep -Seconds 2
            $freeBytes=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
        }
        if($freeBytes -lt 4831838208){throw "Pre-WSL headroom below floor: $freeBytes"}
        $mirror=Join-Path $e5Root $case.root
        if(Test-Path -LiteralPath $mirror){throw "Existing case preserved: $mirror"}
        $started=[DateTimeOffset]::Now.ToString('o')
        & wsl.exe -d Ubuntu-22.04 -u biubiu -- /home/biubiu/nixie-test-venv/bin/python -B ($wslRoot+'/e5_native_case_v2.py') --root ('/home/biubiu/nixie-experiments/'+$case.root) --host-guard-dir ($wslRoot+'/'+$GuardName) --role $case.role --width 2048 --repeat $case.repeat --arrival $case.arrival --worker ($wslRoot+'/e5_app_worker_v2.py')
        $executionExit=$LASTEXITCODE
        if($executionExit -ne 0){throw "Native execution failed for $($case.root), exit=$executionExit"}
        $auditOutput=Join-Path $mirror 'independent-native-audit-v2.json'
        if(Test-Path -LiteralPath $auditOutput){throw 'Existing audit preserved.'}
        & $pythonExe -B (Join-Path $e5Root 'e5_native_audit_v2.py') $mirror --worker-sha256 $manifest.files.'e5_app_worker_v2.py' --controller-sha256 $manifest.files.'e5_native_case_v2.py' --output $auditOutput
        $auditExit=$LASTEXITCODE
        $report=Get-Content -Raw -LiteralPath $auditOutput|ConvertFrom-Json
        $receipts.Add([ordered]@{root=$case.root;role=$case.role;repeat=$case.repeat;arrival=$case.arrival;started_at=$started;finished_at=[DateTimeOffset]::Now.ToString('o');execution_exit=$executionExit;audit_exit=$auditExit;audit_status=$report.status;reference_eligible=$report.reference_eligible;audit_sha256=(Get-FileHash -LiteralPath $auditOutput -Algorithm SHA256).Hash.ToLowerInvariant()})
        Save-Progress 'RUNNING'
        if($auditExit -ne 0 -or $report.status -ne 'PASS' -or -not $report.reference_eligible){throw "Independent Native audit failed: $($case.root)"}
        $activeCase=$null
    }
    Save-Progress 'PASS_THREE_UNEXECUTED_REFERENCES'
}catch{
    $receipts.Add([ordered]@{root=$activeCase;failure=$_.Exception.Message;time=[DateTimeOffset]::Now.ToString('o')})
    Save-Progress 'STOPPED_FAILURE_OR_RESOURCE_GATE'
    throw
}
