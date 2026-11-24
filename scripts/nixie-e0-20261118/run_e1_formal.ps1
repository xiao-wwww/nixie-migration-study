param([string]$BatchName = 'e1-formal-01')
$ErrorActionPreference = 'Stop'
$batchRoot = Join-Path $PSScriptRoot $BatchName
if (Test-Path -LiteralPath $batchRoot) { throw 'New batch directory required.' }
New-Item -ItemType Directory -Path $batchRoot | Out-Null
$mount = '/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e0-20261118'
$guardRoot = Join-Path $PSScriptRoot 'host-guard-e1-formal-01'
if (-not (Test-Path -LiteralPath (Join-Path $guardRoot 'requests'))) { throw 'Host monitor is not ready.' }
$order = @(
    @(1,'original','hybrid'), @(1,'equal','temporal'), @(1,'equal','hybrid'), @(1,'original','temporal'),
    @(2,'equal','hybrid'), @(2,'original','temporal'), @(2,'original','hybrid'), @(2,'equal','temporal'),
    @(3,'original','temporal'), @(3,'equal','hybrid'), @(3,'equal','temporal'), @(3,'original','hybrid')
)
$rows = @()
for ($index = 0; $index -lt $order.Count; $index++) {
    $item = $order[$index]
    $rootName = "resume-20261118-e1formal-r$($item[0])-$($item[1])-$($item[2])-01"
    $rows += [ordered]@{ index=$index+1; repeat=$item[0]; priority=$item[1]; policy=$item[2]; root_name=$rootName; status='UNEXECUTED' }
}
$design = [ordered]@{
    phase='E1_FORMAL_W8192_512M'; planned=12; repetitions_per_cell=3; seeds=@(20,21)
    workload='Pythia 48 requests x 16 tokens, burst 4 every 4 seconds; two W8192 batch128 training workers x 32 steps'
    shmem_mib=512; managed_mib=4096; hostmem_mib=256; hostmem_burst_mib=0; quantum_ms=250
    priorities=@{original=@{llm='interactive';train0='batch';train1='batch'};equal=@{llm='interactive';train0='interactive';train1='interactive'}}
    hybrid_max_active=2; temporal_max_active=1
    training_reference_root='/home/biubiu/nixie-experiments/resume-20261118-low-refs-01'
    foreground_reference_root='/home/biubiu/nixie-experiments/resume-20261118-e1-03'
    windows_stage_start_floor_bytes=4294967296; windows_runtime_floor_bytes=1073741824
    wsl_runtime_floor_bytes=1610612736; gpu_runtime_floor_bytes=1073741824
    ordering='Frozen interleaved order; each cell has three new independent process starts with fixed inputs/seeds. Prior feasibility trials excluded.'
    stop_rule='Stop on first resource, source/reference, numerical, protocol or cleanup failure. Missing logical scene alone is retained and permits continuation. No automatic retry.'
    between_stages='15 seconds idle; read-only wait for at least 4 GiB Windows available, maximum 120 seconds. No forced WSL shutdown or unrelated process changes.'
    case_helper_sha256=(Get-FileHash -LiteralPath (Join-Path $PSScriptRoot 'e1_formal_case.py') -Algorithm SHA256).Hash.ToLowerInvariant()
    orchestrator_sha256=(Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant()
    monitor_sha256=(Get-FileHash -LiteralPath (Join-Path $PSScriptRoot 'watch_memory_e1_formal.ps1') -Algorithm SHA256).Hash.ToLowerInvariant()
    order=$rows
}
$utf8 = [System.Text.UTF8Encoding]::new($false)
[System.IO.File]::WriteAllText((Join-Path $batchRoot 'design.json'), ($design | ConvertTo-Json -Depth 20), $utf8)
Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $batchRoot 'run_e1_formal.ps1')
function Save-Progress {
    $progress = [ordered]@{ planned=12; attempted=@($rows | Where-Object { $_.Contains('started_at') }).Count; passed=@($rows | Where-Object { $_.status -eq 'PASS' }).Count; rows=$rows }
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'progress.json'), ($progress | ConvertTo-Json -Depth 20), $utf8)
}
Save-Progress
try {
    foreach ($row in $rows) {
        if ($row.index -gt 1) { Start-Sleep -Seconds 15 }
        $deadline = [DateTimeOffset]::UtcNow.AddSeconds(120)
        do {
            $availableBytes = [int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory * 1024
            if ($availableBytes -ge 4294967296) { break }
            if ([DateTimeOffset]::UtcNow -ge $deadline) { break }
            Start-Sleep -Seconds 5
        } while ($true)
        $row['windows_before_wsl_bytes'] = $availableBytes
        if ($availableBytes -lt 4294967296) {
            $row.status='NOT_RUN_HOST_RESOURCE'; Save-Progress
            Write-Output "FORMAL_STOP host memory before stage $($row.index)"
            break
        }
        $row.status='RUNNING'; $row['started_at']=[DateTimeOffset]::Now.ToString('o'); Save-Progress
        Write-Output "FORMAL_START $($row.index)/12 r$($row.repeat) $($row.priority) $($row.policy)"
        $runRoot = '/home/biubiu/nixie-experiments/' + $row.root_name
        $log = Join-Path $batchRoot ("case-$($row.index).log")
        & wsl.exe -d Ubuntu-22.04 -u biubiu -- env PYTHONDONTWRITEBYTECODE=1 /home/biubiu/nixie-test-venv/bin/python "$mount/e1_formal_case.py" --priority $row.priority --policy $row.policy --repeat $row.repeat --root $runRoot --reference-root /home/biubiu/nixie-experiments/resume-20261118-low-refs-01 --host-guard-dir "$mount/host-guard-e1-formal-01" *> $log
        $row['exit_code'] = $LASTEXITCODE
        $row['finished_at']=[DateTimeOffset]::Now.ToString('o')
        $completionPath = Join-Path (Join-Path $PSScriptRoot $row.root_name) 'completion.json'
        if (Test-Path -LiteralPath $completionPath) {
            $completion = Get-Content -LiteralPath $completionPath -Raw | ConvertFrom-Json
            $row['completion_status']=$completion.status; $row['cleanup_status']=$completion.cleanup.status
            if ($row.exit_code -eq 0 -and $completion.status -eq 'PASS' -and $completion.cleanup.status -eq 'PASS') { $row.status='PASS' } else { $row.status='FAIL' }
        } else { $row.status='FAIL_MISSING_COMPLETION' }
        Save-Progress
        Write-Output "FORMAL_RESULT $($row.index)/12 $($row.status)"
        if ($row.status -ne 'PASS') { break }
    }
} catch {
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'orchestrator-error.txt'), $_.ToString(), $utf8)
    Write-Output "FORMAL_ORCHESTRATOR_ERROR $_"
} finally {
    Save-Progress
    [System.IO.File]::WriteAllText((Join-Path $guardRoot 'stop'), 'formal batch finished', $utf8)
}
Write-Output "FORMAL_BATCH_FINISHED passed=$(@($rows | Where-Object { $_.status -eq 'PASS' }).Count)/12"
