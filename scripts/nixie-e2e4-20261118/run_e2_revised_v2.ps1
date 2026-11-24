param(
    [Parameter(Mandatory=$true)][ValidateSet('calibration','formal')][string]$Phase,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$BatchName,
    [Parameter(Mandatory=$true)][string]$HostGuardDirectory,
    [ValidateSet('768m','1024m')][string]$Shmem='768m',
    [ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$CalibrationRootName
)
$ErrorActionPreference='Stop'
$utf8=[System.Text.UTF8Encoding]::new($false)
$batchRoot=Join-Path $PSScriptRoot $BatchName
if (Test-Path -LiteralPath $batchRoot) { throw 'A new batch directory is required' }
$guardRoot=(Resolve-Path -LiteralPath $HostGuardDirectory).Path
foreach ($folder in @('requests','responses')) {
    if (-not (Test-Path -LiteralPath (Join-Path $guardRoot $folder) -PathType Container)) { throw 'The unique-nonce host monitor must already be running' }
}
function Wsl-Path([string]$Path) {
    $resolved=[System.IO.Path]::GetFullPath($Path)
    if ($resolved -notmatch '^([A-Za-z]):\\(.*)$') { throw 'Expected an absolute Windows drive path' }
    return '/mnt/'+$Matches[1].ToLowerInvariant()+'/'+$Matches[2].Replace('\','/')
}
$mount=Wsl-Path $PSScriptRoot
$guardMount=Wsl-Path $guardRoot
$manifest=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'e2_frozen_manifest_v2.json') -Raw | ConvertFrom-Json
$declaration=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'e2_revised_design_v2.json') -Raw | ConvertFrom-Json
function Assert-Frozen {
    foreach ($file in $manifest.files.PSObject.Properties) {
        if ((Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $file.Name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $file.Value) { throw "Frozen input changed: $($file.Name)" }
    }
    if ((Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $manifest.worker.path) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $manifest.worker.sha256) { throw 'Frozen worker changed' }
}
Assert-Frozen
$e1=Get-Content -LiteralPath (Join-Path $PSScriptRoot '../nixie-e0-20261118/e1-formal-01/progress.json') -Raw | ConvertFrom-Json
if ($e1.passed -ne 12) { throw 'All 12 formal E1 cases must have passed first' }
if ($Phase -eq 'formal') {
    if (-not $CalibrationRootName) { throw 'Formal cases require one explicit passed calibration root name' }
    $calibrationPath=Join-Path $PSScriptRoot $CalibrationRootName
    $calibration=Get-Content -LiteralPath (Join-Path $calibrationPath 'completion.json') -Raw | ConvertFrom-Json
    if ($calibration.phase -ne 'E2_REVISED_THREE_PROCESS_CALIBRATION' -or $calibration.status -ne 'PASS' -or $calibration.formal_gate_status -notin @('PASS','NOT_COVERED') -or $calibration.cleanup.status -ne 'PASS' -or $calibration.shmem -ne $Shmem) { throw 'Calibration execution, formal gate, SHM or cleanup did not pass' }
    $setupGate=Get-Content -LiteralPath (Join-Path $calibrationPath 'formal-gate.json') -Raw | ConvertFrom-Json
    $allowedMissing='No unique actual pending A Kernel block/resume covering B reclamation'
    if (@($setupGate.errors).Count -or @($setupGate.missing_evidence | Where-Object { $_ -ne $allowedMissing }).Count) { throw 'Setup has an error or nonpermitted missing evidence' }
    $rows=@($declaration.formal_order | ForEach-Object { [ordered]@{repeat=[int]$_.repeat;condition=$_.condition;root_name="resume-$BatchName-r$($_.repeat)-$($_.condition)";status='UNEXECUTED'} })
} else {
    if ($CalibrationRootName) { throw 'Calibration cannot reuse a calibration reference or formal repeat' }
    $rows=@([ordered]@{repeat=$null;condition='pressure';root_name="resume-$BatchName-pressure";status='UNEXECUTED'})
}
foreach ($row in $rows) {
    if (Test-Path -LiteralPath (Join-Path $PSScriptRoot $row.root_name)) { throw "Existing mirror: $($row.root_name)" }
}
New-Item -ItemType Directory -Path $batchRoot | Out-Null
$batchDesign=[ordered]@{phase=$Phase;shmem=$Shmem;planned=$rows.Count;formal_repetitions=$(if($Phase -eq 'formal'){5}else{0});order=$rows;frozen_files=$manifest;declaration_sha256=(Get-FileHash -LiteralPath (Join-Path $PSScriptRoot 'e2_revised_design_v2.json') -Algorithm SHA256).Hash.ToLowerInvariant();calibration_root_name=$CalibrationRootName;host_guard_directory=$guardRoot;stop_rule='Stop on execution/correctness/protocol/resource/cleanup failure. Retain scene-only NOT_COVERED and finish frozen formal order without replacement. No automatic next-phase promotion.'}
if ($Phase -eq 'formal') { $batchDesign['calibration_completion_sha256']=(Get-FileHash -LiteralPath (Join-Path $calibrationPath 'completion.json') -Algorithm SHA256).Hash.ToLowerInvariant() }
[System.IO.File]::WriteAllText((Join-Path $batchRoot 'design.json'),($batchDesign | ConvertTo-Json -Depth 20),$utf8)
Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $batchRoot 'run_e2_revised.ps1')
function Save-Progress {
    $progress=[ordered]@{phase=$Phase;planned=$rows.Count;attempted=@($rows | Where-Object {$_.Contains('started_at')}).Count;passed=@($rows | Where-Object {$_.status -eq 'PASS'}).Count;not_covered=@($rows | Where-Object {$_.status -eq 'NOT_COVERED'}).Count;failed=@($rows | Where-Object {$_.status -like 'FAIL*'}).Count;unexecuted=@($rows | Where-Object {$_.status -eq 'UNEXECUTED'}).Count;rows=$rows;scope='No automatic success-subset or E3/E4 promotion; preserve all 15 formal denominators'}
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'progress.json'),($progress | ConvertTo-Json -Depth 20),$utf8)
}
Save-Progress
try {
    foreach ($row in $rows) {
        Assert-Frozen
        Start-Sleep -Seconds 15
        $recoveryDeadline=[DateTimeOffset]::UtcNow.AddSeconds(120)
        do {
            $row['windows_before_wsl_bytes']=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
            if ($row.windows_before_wsl_bytes -ge 4294967296) { break }
            if ([DateTimeOffset]::UtcNow -ge $recoveryDeadline) { break }
            Start-Sleep -Seconds 5
        } while ($true)
        if ($row.windows_before_wsl_bytes -lt 4294967296) { $row.status='FAIL_NOT_RUN_HOST_RESOURCE';Save-Progress;break }
        $row.status='RUNNING';$row['started_at']=[DateTimeOffset]::Now.ToString('o');Save-Progress
        $runRoot='/home/biubiu/nixie-experiments/'+$row.root_name
        $arguments=@('-d','Ubuntu-22.04','-u','biubiu','--','env','PYTHONDONTWRITEBYTECODE=1','/home/biubiu/nixie-test-venv/bin/python','-B',"$mount/e2_revised_case_v2.py",'--phase',$Phase,'--condition',$row.condition,'--shmem',$Shmem,'--root',$runRoot,'--host-guard-dir',$guardMount)
        if ($Phase -eq 'formal') { $arguments+=@('--repeat',[string]$row.repeat,'--calibration-root',('/home/biubiu/nixie-experiments/'+$CalibrationRootName)) }
        $row['argv']=@('wsl.exe')+$arguments;Save-Progress
        Write-Output "E2_REVISED_START $Phase repeat=$($row.repeat) condition=$($row.condition)"
        & wsl.exe @arguments *> (Join-Path $batchRoot ($row.root_name+'.log'))
        $row['exit_code']=$LASTEXITCODE;$row['finished_at']=[DateTimeOffset]::Now.ToString('o')
        $completionPath=Join-Path (Join-Path $PSScriptRoot $row.root_name) 'completion.json'
        $row.status='FAIL_MISSING_COMPLETION'
        if (Test-Path -LiteralPath $completionPath) {
            $completion=Get-Content -LiteralPath $completionPath -Raw | ConvertFrom-Json
            $row['completion_status']=$completion.status;$row['cleanup_status']=$completion.cleanup.status;$row['formal_gate_status']=$completion.formal_gate_status
            $row['completion_sha256']=(Get-FileHash -LiteralPath $completionPath -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($row.exit_code -eq 0 -and $completion.status -eq 'PASS' -and $completion.cleanup.status -eq 'PASS') {
                if ($completion.formal_gate_status -eq 'PASS') { $row.status='PASS' }
                elseif ($completion.formal_gate_status -eq 'NOT_COVERED') { $row.status='NOT_COVERED' }
                else { $row.status='FAIL_GATE' }
            } else { $row.status='FAIL' }
        }
        Save-Progress;Write-Output "E2_REVISED_RESULT $($row.condition) $($row.status)"
        if ($row.status -notin @('PASS','NOT_COVERED')) { break }
    }
} catch {
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'orchestrator-error.txt'),$_.ToString(),$utf8)
    Write-Output "E2_REVISED_ERROR $_"
} finally {
    Save-Progress
    # The root task owns this monitor and stops it after all intended stages.
}
Write-Output "E2_REVISED_FINISHED passed=$(@($rows | Where-Object {$_.status -eq 'PASS'}).Count)/$($rows.Count)"
