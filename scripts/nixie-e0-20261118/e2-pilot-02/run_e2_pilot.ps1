$ErrorActionPreference = 'Stop'
$batchRoot = Join-Path $PSScriptRoot 'e2-pilot-02'
$guardRoot = Join-Path $PSScriptRoot 'host-guard-e2-pilot-02'
$mount = '/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e0-20261118'
$utf8 = [System.Text.UTF8Encoding]::new($false)
if (Test-Path -LiteralPath $batchRoot) { throw 'New batch directory required' }
if (-not (Test-Path -LiteralPath (Join-Path $guardRoot 'requests'))) { throw 'Host monitor must be ready' }
$e1 = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'e1-formal-01/progress.json') -Raw | ConvertFrom-Json
if ($e1.passed -ne 12) { throw 'E1 must have completed all 12 cases first' }
$identities = @{'e2_pressure_worker.py'='bcc3f12cb61fc0b51440ba892e217868ae4ed8280ff3f012f15fa1003f3b73b5';'e2_pressure_pilot_v2.py'='a62a35d57e37d7765021c7c521d91673276e6a5db216edeaa43f6ff16cfde597'}
foreach ($name in $identities.Keys) {
    if ((Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $identities[$name]) { throw "Frozen helper changed: $name" }
}
New-Item -ItemType Directory -Path $batchRoot | Out-Null
$rows = @('a-c','roomy','pressure') | ForEach-Object { [ordered]@{ condition=$_; root_name="resume-20261118-e2pilot-$_-02"; status='UNEXECUTED' } }
$design = [ordered]@{ planned=3; formal_repetitions=0; phase='E2_INDEPENDENT_PRESSURE_CALIBRATION'; order=$rows; helpers=$identities; requests=100; interval_ms=10; trigger_offset_ms=500; A_mib=8; B_mib=256; C_mib=256; managed_mib=@{'a-c'=288;roomy=544;pressure=288}; shmem_mib=512; max_active=2; kernel_work_per_request='1024 x 128 MAD'; scope='Three new single attempts. Auxiliary C is present in every condition; this is not the original formal E2 matrix. Pressure coverage requires independent protocol audit.'; stop_rule='Stop on any workload, resource, protocol, ownership or cleanup failure; missing pressure coverage is retained. No automatic retry.' }
[System.IO.File]::WriteAllText((Join-Path $batchRoot 'design.json'), ($design | ConvertTo-Json -Depth 15), $utf8)
Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $batchRoot 'run_e2_pilot.ps1')
function Save-Progress {
    $progress=[ordered]@{planned=3;formal_repetitions=0;attempted=@($rows | Where-Object { $_.Contains('started_at') }).Count;passed=@($rows | Where-Object { $_.status -eq 'PASS' }).Count;rows=$rows}
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'progress.json'), ($progress | ConvertTo-Json -Depth 15), $utf8)
}
Save-Progress
try {
    foreach ($row in $rows) {
        Start-Sleep -Seconds 15
        $row['windows_before_wsl_bytes']=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory * 1024
        if ($row.windows_before_wsl_bytes -lt 4294967296) { $row.status='NOT_RUN_HOST_RESOURCE'; Save-Progress; break }
        $row.status='RUNNING'; $row['started_at']=[DateTimeOffset]::Now.ToString('o'); Save-Progress
        Write-Output "E2_PILOT_START $($row.condition)"
        $runRoot='/home/biubiu/nixie-experiments/'+$row.root_name
        & wsl.exe -d Ubuntu-22.04 -u biubiu -- env PYTHONDONTWRITEBYTECODE=1 /home/biubiu/nixie-test-venv/bin/python -B "$mount/e2_pressure_pilot_v2.py" --condition $row.condition --root $runRoot --host-guard-dir "$mount/host-guard-e2-pilot-02" *> (Join-Path $batchRoot ($row.condition+'.log'))
        $row['exit_code']=$LASTEXITCODE; $row['finished_at']=[DateTimeOffset]::Now.ToString('o')
        $path=Join-Path (Join-Path $PSScriptRoot $row.root_name) 'completion.json'
        $row.status='FAIL_MISSING_COMPLETION'
        if (Test-Path -LiteralPath $path) {
            $result=Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            $row['completion_status']=$result.status; $row['cleanup_status']=$result.cleanup.status; $row['scene_status']=$result.scene_status
            if ($row.exit_code -eq 0 -and $result.status -eq 'PASS' -and $result.cleanup.status -eq 'PASS') { $row.status='PASS' } else { $row.status='FAIL' }
        }
        Save-Progress; Write-Output "E2_PILOT_RESULT $($row.condition) $($row.status) $($row.scene_status)"
        if ($row.status -ne 'PASS') { break }
    }
} catch {
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'orchestrator-error.txt'), $_.ToString(), $utf8)
    Write-Output "E2_PILOT_ERROR $_"
} finally {
    Save-Progress
    [System.IO.File]::WriteAllText((Join-Path $guardRoot 'stop'), 'pilot batch finished', $utf8)
}
Write-Output "E2_PILOT_FINISHED passed=$(@($rows | Where-Object { $_.status -eq 'PASS' }).Count)/3"
