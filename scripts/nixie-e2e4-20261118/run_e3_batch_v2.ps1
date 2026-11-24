param(
    [Parameter(Mandatory=$true)][ValidateSet('pilot','formal')][string]$Phase,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$BatchName,
    [Parameter(Mandatory=$true)][string]$HostGuardDirectory,
    [string]$Controller='e3_local_case_v2.py',
    [string]$Worker='e3e4_worker_v2.py',
    [string]$BuildDirectory='build-bounded-01',
    [string]$PilotBatchName
)
$ErrorActionPreference='Stop'
$utf8=[System.Text.UTF8Encoding]::new($false)
$batchRoot=Join-Path $PSScriptRoot $BatchName
if (Test-Path -LiteralPath $batchRoot) { throw 'A new batch root is required' }
$guardRoot=(Resolve-Path -LiteralPath $HostGuardDirectory).Path
function Wsl-Path([string]$Path) {
    $resolved=[System.IO.Path]::GetFullPath($Path)
    if ($resolved -notmatch '^([A-Za-z]):\\(.*)$') { throw 'Expected Windows drive path' }
    return '/mnt/'+$Matches[1].ToLowerInvariant()+'/'+$Matches[2].Replace('\','/')
}
$mount=Wsl-Path $PSScriptRoot
$guardMount=Wsl-Path $guardRoot
$buildPath=Join-Path $PSScriptRoot "$BuildDirectory/build-manifest.json"
$build=Get-Content -LiteralPath $buildPath -Raw|ConvertFrom-Json
if ($build.status -ne 'PASS') { throw 'The isolated build and CPU regressions must pass' }
$entry=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'e2-revised-formal-01/cohort-re-audit-v2.json') -Raw|ConvertFrom-Json
if ($entry.hard_errors.Count -or $entry.eligible_complete_triplet_repeats.Count -eq 0) { throw 'No validated E2 entry evidence' }
$frozen=[ordered]@{}
foreach ($name in @($Controller,$Worker,'e3_independent_checker.py',"$BuildDirectory/build-manifest.json",'core-bounded-source-review/source-manifest.json','run_e3_batch_v2.ps1')) {
    $frozen[$name]=(Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Assert-Frozen {
    foreach ($name in $frozen.Keys) {
        if ((Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $frozen[$name]) { throw "Frozen E3 input changed: $name" }
    }
}
if ($Phase -eq 'formal') {
    if (-not $PilotBatchName) { throw 'Explicit pilot prerequisite required' }
    $pilot=Get-Content -LiteralPath (Join-Path $PSScriptRoot "$PilotBatchName/progress.json") -Raw|ConvertFrom-Json
    if ($pilot.passed -ne 4 -or $pilot.failed -ne 0) { throw 'All four pilots must pass before formal' }
    $pilotDesign=Get-Content -LiteralPath (Join-Path $PSScriptRoot "$PilotBatchName/design.json") -Raw|ConvertFrom-Json
    foreach ($name in $frozen.Keys) {
        if ($pilotDesign.frozen_files.$name -ne $frozen[$name]) { throw "Formal inputs differ from pilot: $name" }
    }
}
$seeds=if($Phase -eq 'formal'){@(20,21,22)}else{@(20)}
$cases=@(foreach ($size in @(16,256)) {
    foreach ($seed in $seeds) {
        $rounds=if($Phase -eq 'pilot'){2}elseif($size -eq 16){100}else{10}
        $events=@(for($i=0;$i -lt $rounds;$i++) { [ordered]@{round_id=$i;planned_pause=$(if($i%2 -eq 0){'idle'}else{'inflight'})} })
        foreach ($mode in @('control','local')) {
            $caseId="b$size-s$seed-$mode"
            [ordered]@{case_id=$caseId;mode=$mode;size_mib=$size;seed=$seed;roundtrips=$rounds;events=$events;root="../resume-$BatchName-$caseId";reference_case_id=$(if($mode -eq 'local'){"b$size-s$seed-control"}else{$null})}
        }
    }
})
$rows=@($cases|ForEach-Object {[ordered]@{case_id=$_.case_id;root_name="resume-$BatchName-$($_.case_id)";status='UNEXECUTED'}})
New-Item -ItemType Directory -Path $batchRoot|Out-Null
$design=[ordered]@{schema='e3-frozen-batch-v2-exit-lifecycle';phase=$Phase;planned_runs=$cases.Count;cases=$cases;
    planned_migration_roundtrips=$(if($Phase -eq 'formal'){330}else{4});planned_reference_roundtrips=$(if($Phase -eq 'formal'){330}else{4});
    progress_policy='per_size_seed_pause_direction_at_least_one_v1';frozen_files=$frozen;
    E2_entry=$entry.decision;E2_eligible_repeats=$entry.eligible_complete_triplet_repeats;E2_total_denominator=15;E2_pressure_total_denominator=5;
    source_root=$build.source_root;pilot_batch=$PilotBatchName;
    stop_rule='Stop on any execution, numerical, identity, protocol, resource or cleanup error. Preserve scene-only misses and never replace formal cases.';
    progress_rule='Retain every direction-window observation. Require at least one checksum-verified complete A request inside a positive copy RPC per size/seed/planned pause/direction; all B roundtrips must be numerically and protocol-correct.'}
[System.IO.File]::WriteAllText((Join-Path $batchRoot 'design.json'),($design|ConvertTo-Json -Depth 25),$utf8)
function Save-Progress {
    $progress=[ordered]@{phase=$Phase;planned=$rows.Count;attempted=@($rows|Where-Object {$_.Contains('started_at')}).Count;
      passed=@($rows|Where-Object {$_.status -eq 'PASS'}).Count;not_covered=@($rows|Where-Object {$_.status -eq 'NOT_COVERED'}).Count;
      failed=@($rows|Where-Object {$_.status -like 'FAIL*'}).Count;unexecuted=@($rows|Where-Object {$_.status -eq 'UNEXECUTED'}).Count;rows=$rows}
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'progress.json'),($progress|ConvertTo-Json -Depth 15),$utf8)
}
Save-Progress
try {
    for ($index=0;$index -lt $cases.Count;$index++) {
        $case=$cases[$index];$row=$rows[$index];Assert-Frozen
        Start-Sleep -Seconds 15
        $recovery=[DateTimeOffset]::UtcNow.AddSeconds(120)
        do {
            $free=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
            if($free -ge 4294967296 -or [DateTimeOffset]::UtcNow -ge $recovery){break}
            Start-Sleep -Seconds 5
        }while($true)
        $row['windows_before_bytes']=$free
        if($free -lt 4294967296){$row.status='FAIL_NOT_RUN_HOST_RESOURCE';Save-Progress;break}
        $row.status='RUNNING';$row['started_at']=[DateTimeOffset]::Now.ToString('o');Save-Progress
        $runRoot='/home/biubiu/nixie-experiments/'+$row.root_name
        $arguments=@('-d','Ubuntu-22.04','-u','biubiu','--','env','PYTHONDONTWRITEBYTECODE=1','/home/biubiu/nixie-test-venv/bin/python','-B',"$mount/$Controller",'--phase',$Phase,'--mode',$case.mode,'--size-mib',[string]$case.size_mib,'--seed',[string]$case.seed,'--root',$runRoot,'--repo',$build.source_root,'--build-manifest',"$mount/$BuildDirectory/build-manifest.json",'--host-guard-dir',$guardMount)
        if($case.mode -eq 'local'){$arguments+=@('--reference-root',('/home/biubiu/nixie-experiments/resume-'+$BatchName+'-'+$case.reference_case_id))}
        $row['argv']=@('wsl.exe')+$arguments;Save-Progress
        Write-Output "E3_START $Phase $($case.case_id)"
        & wsl.exe @arguments *> (Join-Path $batchRoot ($case.case_id+'.log'))
        $row['exit_code']=$LASTEXITCODE;$row['finished_at']=[DateTimeOffset]::Now.ToString('o')
        $completionPath=Join-Path $PSScriptRoot ($row.root_name+'/completion.json');$row.status='FAIL_MISSING_COMPLETION'
        if(Test-Path -LiteralPath $completionPath){
            $completion=Get-Content -LiteralPath $completionPath -Raw|ConvertFrom-Json
            $row['completion_sha256']=(Get-FileHash -LiteralPath $completionPath -Algorithm SHA256).Hash.ToLowerInvariant()
            $row['validation_status']=$completion.validation_status;$row['cleanup_status']=$completion.cleanup.status
            if($row.exit_code -eq 0 -and $completion.status -eq 'PASS' -and $completion.cleanup.status -eq 'PASS'){
                if($completion.validation_status -eq 'PASS'){$row.status='PASS'}
                elseif($completion.validation_status -eq 'NOT_COVERED'){$row.status='NOT_COVERED'}
                else{$row.status='FAIL_VALIDATION'}
            }else{$row.status='FAIL'}
        }
        Save-Progress;Write-Output "E3_RESULT $($case.case_id) $($row.status)"
        if($row.status -notin @('PASS','NOT_COVERED')){break}
        if($case.mode -eq 'control' -and $row.status -ne 'PASS'){break}
    }
}catch{
    [System.IO.File]::WriteAllText((Join-Path $batchRoot 'orchestrator-error.txt'),$_.ToString(),$utf8)
    Write-Output "E3_BATCH_ERROR $_"
}finally{Save-Progress}
Write-Output "E3_FINISHED $Phase passed=$(@($rows|Where-Object {$_.status -eq 'PASS'}).Count)/$($rows.Count)"
