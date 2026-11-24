param(
 [Parameter(Mandatory=$true)][ValidateSet('calibration','formal')][string]$Phase,
 [Parameter(Mandatory=$true)][ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$BatchName,
 [Parameter(Mandatory=$true)][string]$HostGuardDirectory,
 [string]$CalibrationBatchName,
 [string]$Controller='e4_case_v2.py',[string]$Worker='e4_worker.py',[string]$Checker='e4_independent_checker_v2.py',
 [ValidateSet(64,128)][int]$Grid=128,[ValidateSet(128,256)][int]$Threads=128,[ValidateSet(64,128,256)][int]$Iterations=128,
 [ValidateSet(8,16,32)][int]$MemoryPasses=16,[ValidateSet('1536m')][string]$Shmem='1536m'
)
$ErrorActionPreference='Stop';$utf8=[System.Text.UTF8Encoding]::new($false)
if(($Grid*$Threads+3*$Grid)*8*200 -gt 33554432){throw 'The 200 result slots exceed the fixed output allocation'}
$batchRoot=Join-Path $PSScriptRoot $BatchName
if(Test-Path -LiteralPath $batchRoot){throw 'A new E4 batch root is required'}
function Wsl-Path([string]$path){
 $absolute=[System.IO.Path]::GetFullPath($path)
 if($absolute -notmatch '^([A-Za-z]):\\(.*)$'){throw 'Expected drive path'}
 return '/mnt/'+$Matches[1].ToLowerInvariant()+'/'+$Matches[2].Replace('\','/')
}
$mount=Wsl-Path $PSScriptRoot;$guard=Wsl-Path (Resolve-Path -LiteralPath $HostGuardDirectory).Path
$build=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'build-bounded-01/build-manifest.json') -Raw|ConvertFrom-Json
$e3Path=Join-Path $PSScriptRoot 'e3-formal-01/independent-batch-audit.json'
$e3=Get-Content -LiteralPath $e3Path -Raw|ConvertFrom-Json
$e3Provenance=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'e3-formal-01/loaded-code-and-exit-audit-v2.json') -Raw|ConvertFrom-Json
if($build.status -ne 'PASS' -or $e3.status -ne 'PASS' -or $e3.E4_eligible -ne $true -or $e3Provenance.status -ne 'PASS'){throw 'Formal E3 and isolated build prerequisites must pass'}
# Do not retain the large detailed E3 event graph throughout all GPU cases.
$e3=$null;$e3Provenance=$null
[System.GC]::Collect();[System.GC]::WaitForPendingFinalizers();[System.GC]::Collect()
$preWslStartFloor=4831838208
$frozen=[ordered]@{}
foreach($name in @($Controller,$Worker,$Checker,'e4-timing-policy-v2.json','e3_independent_checker.py','build-bounded-01/build-manifest.json','core-bounded-source-review/source-manifest.json','run_e4_batch_v2.ps1')){
 $frozen[$name]=(Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Assert-Frozen{foreach($name in $frozen.Keys){if((Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $frozen[$name]){throw "Frozen E4 input changed: $name"}}}
$configuration=[ordered]@{grid=$Grid;threads=$Threads;iterations=$Iterations;memory_passes=$MemoryPasses;shmem=$Shmem}
$timingPolicy=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'e4-timing-policy-v2.json') -Raw|ConvertFrom-Json
$prerequisites=[ordered]@{e3=[ordered]@{path='../e3-formal-01/independent-batch-audit.json';sha256=(Get-FileHash -LiteralPath $e3Path -Algorithm SHA256).Hash.ToLowerInvariant()};size_calibrations=[ordered]@{}}
$eligibleSizes=@(16,256,1024)
if($Phase -eq 'formal'){
 if(-not $CalibrationBatchName){throw 'An explicit independently audited calibration batch is required'}
 $calRoot=Join-Path $PSScriptRoot $CalibrationBatchName
 $calDesign=Get-Content -LiteralPath (Join-Path $calRoot 'design.json') -Raw|ConvertFrom-Json
 foreach($name in $frozen.Keys){if($calDesign.frozen_files.$name -ne $frozen[$name]){throw "Calibration input differs: $name"}}
 foreach($name in $configuration.Keys){if($calDesign.configuration.$name -ne $configuration[$name]){throw "Calibration workload differs: $name"}}
 $eligibleSizes=@()
 foreach($size in @(16,256,1024)){
  $receiptName="size-$size-calibration.json";$receiptPath=Join-Path $calRoot $receiptName
  if(Test-Path -LiteralPath $receiptPath){
   $receipt=Get-Content -LiteralPath $receiptPath -Raw|ConvertFrom-Json
   $prerequisites.size_calibrations[[string]$size]=[ordered]@{path="../$CalibrationBatchName/$receiptName";sha256=(Get-FileHash -LiteralPath $receiptPath -Algorithm SHA256).Hash.ToLowerInvariant()}
   if($receipt.status -eq 'PASS'){$eligibleSizes+=@($size)}
  }
 }
 if(16 -notin $eligibleSizes -or 256 -notin $eligibleSizes){throw 'Both 16 and 256 MiB calibration gates must pass'}
 if($prerequisites.size_calibrations.Contains('1024')){$prerequisites['large_b_1024']=$prerequisites.size_calibrations['1024']}
}
$repeats=if($Phase -eq 'formal'){@(1,2,3,4,5)}else{@(1)}
$cases=@(foreach($size in @(16,256,1024)){
 foreach($repeat in $repeats){
  $kinds=@('compute','memory','intermittent')
  for($shift=0;$shift -lt 3;$shift++){
   $aKind=$kinds[($shift+$repeat-1)%3];$seed=19+$repeat
   $modes=if($repeat%2 -eq 1){@('control','global','local')}else{@('control','local','global')}
   foreach($mode in $modes){
    $id="b$size-$aKind-r$repeat-$mode"
    [ordered]@{case_id=$id;root="../resume-$BatchName-$id";phase=$Phase;mode=$mode;size_mib=$size;seed=$seed;repeat=$repeat;a_kind=$aKind;reference_case_id=$(if($mode -ne 'control'){"b$size-$aKind-r$repeat-control"}else{$null})}
   }
  }
 }
})
$expectedCount=if($Phase -eq 'formal'){135}else{27}
if($cases.Count -ne $expectedCount -or @($cases.case_id|Select-Object -Unique).Count -ne $expectedCount){throw 'E4 denominator or case identity error'}
$rows=@($cases|ForEach-Object {[ordered]@{case_id=$_.case_id;root_name="resume-$BatchName-$($_.case_id)";size_mib=$_.size_mib;status='UNEXECUTED';eligibility=$(if($_.size_mib -in $eligibleSizes){'ELIGIBLE'}else{'SIZE_CALIBRATION_NOT_PASSED'})}})
New-Item -ItemType Directory -Path $batchRoot|Out-Null
$design=[ordered]@{schema='e4-batch-v1';phase=$Phase;measurement_policy='fixed_arrivals_host_sync_completion_postwindow_verification_v1';timing_policy=$timingPolicy;
 planned_runs=$cases.Count;cases=$cases;frozen_files=$frozen;configuration=$configuration;prerequisites=$prerequisites;
 eligible_sizes_mib=$eligibleSizes;original_formal_denominator=135;calibration_batch=$CalibrationBatchName;pre_wsl_start_floor_bytes=$preWslStartFloor;inside_case_start_floor_bytes=4294967296;
 order_rule='Within each paired block control is first; global/local alternate by repeat. The control comparison retains this order limitation; global/local ordering is alternated, not fully randomized.';
 stop_rule='Stop on any numerical/protocol/identity/resource/cleanup failure. Retain scene-only misses, never replace formal results. A size without a valid calibration is not run; its original cells remain UNEXECUTED.'}
[System.IO.File]::WriteAllText((Join-Path $batchRoot 'design.json'),($design|ConvertTo-Json -Depth 25),$utf8)
function Save-Progress{
 $progress=[ordered]@{phase=$Phase;planned=$rows.Count;attempted=@($rows|Where-Object {$_.Contains('started_at')}).Count;
 passed=@($rows|Where-Object {$_.status -eq 'PASS'}).Count;not_covered=@($rows|Where-Object {$_.status -eq 'NOT_COVERED'}).Count;
 failed=@($rows|Where-Object {$_.status -like 'FAIL*'}).Count;unexecuted=@($rows|Where-Object {$_.status -eq 'UNEXECUTED'}).Count;rows=$rows}
 [System.IO.File]::WriteAllText((Join-Path $batchRoot 'progress.json'),($progress|ConvertTo-Json -Depth 20),$utf8)
}
Save-Progress
try{
 for($i=0;$i -lt $cases.Count;$i++){
  $case=$cases[$i];$row=$rows[$i]
  if($row.eligibility -ne 'ELIGIBLE'){continue}
  Assert-Frozen
  Start-Sleep -Seconds 5
  $deadline=[DateTimeOffset]::UtcNow.AddSeconds(120)
  do{
   $free=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
   if($free -ge $preWslStartFloor -or [DateTimeOffset]::UtcNow -ge $deadline){break}
   Start-Sleep -Seconds 5
  }while($true)
  if($free -lt $preWslStartFloor){$row.status='FAIL_NOT_RUN_HOST_RESOURCE';Save-Progress;break}
  $row.status='RUNNING';$row['started_at']=[DateTimeOffset]::Now.ToString('o');$row['windows_before_bytes']=$free;Save-Progress
  $arguments=@('-d','Ubuntu-22.04','-u','biubiu','--','env','PYTHONDONTWRITEBYTECODE=1','/home/biubiu/nixie-test-venv/bin/python','-B',"$mount/$Controller",'--phase',$Phase,'--mode',$case.mode,'--size-mib',[string]$case.size_mib,'--repeat',[string]$case.repeat,'--a-kind',$case.a_kind,'--root',('/home/biubiu/nixie-experiments/'+$row.root_name),'--repo',$build.source_root,'--build-manifest',"$mount/build-bounded-01/build-manifest.json",'--host-guard-dir',$guard,'--shmem',$Shmem,'--grid',[string]$Grid,'--iterations',[string]$Iterations,'--memory-passes',[string]$MemoryPasses)
  if($case.mode -ne 'control'){$arguments+=@('--reference-root',('/home/biubiu/nixie-experiments/resume-'+$BatchName+'-'+$case.reference_case_id))}
  $arguments+=@('--threads',[string]$Threads,'--e3-gate',"$mount/e3-formal-01/independent-batch-audit.json",'--e3-manifest',"$mount/e3-formal-01/design.json")
  if($Phase -eq 'formal'){
   $calibrationCase="resume-$CalibrationBatchName-b$($case.size_mib)-$($case.a_kind)-r1-$($case.mode)"
   $arguments+=@('--calibration-root',('/home/biubiu/nixie-experiments/'+$calibrationCase),'--calibration-gate',"$mount/$CalibrationBatchName/size-$($case.size_mib)-calibration.json",'--calibration-manifest',"$mount/$CalibrationBatchName/design.json")
  }
  $row['argv']=@('wsl.exe')+$arguments;Save-Progress;Write-Output "E4_START $Phase $($case.case_id)"
  & wsl.exe @arguments *> (Join-Path $batchRoot ($case.case_id+'.log'))
  $row['exit_code']=$LASTEXITCODE;$row['finished_at']=[DateTimeOffset]::Now.ToString('o');$row.status='FAIL_MISSING_COMPLETION'
  $completionPath=Join-Path $PSScriptRoot ($row.root_name+'/completion.json')
  if(Test-Path -LiteralPath $completionPath){
   $completion=Get-Content -LiteralPath $completionPath -Raw|ConvertFrom-Json
   $row['completion_sha256']=(Get-FileHash -LiteralPath $completionPath -Algorithm SHA256).Hash.ToLowerInvariant();$row['validation_status']=$completion.validation_status;$row['cleanup_status']=$completion.cleanup.status
   if($row.exit_code -eq 0 -and $completion.status -eq 'PASS' -and $completion.cleanup.status -eq 'PASS'){
    if($completion.validation_status -eq 'PASS'){$row.status='PASS'}elseif($completion.validation_status -eq 'NOT_COVERED'){$row.status='NOT_COVERED'}else{$row.status='FAIL_VALIDATION'}
   }else{$row.status='FAIL'}
  }
  Save-Progress;Write-Output "E4_RESULT $($case.case_id) $($row.status)"
  if($row.status -notin @('PASS','NOT_COVERED')){break}
  if($case.mode -eq 'control' -and $row.status -ne 'PASS'){break}
 }
}catch{
 [System.IO.File]::WriteAllText((Join-Path $batchRoot 'orchestrator-error.txt'),$_.ToString(),$utf8);Write-Output "E4_ERROR $_"
}finally{Save-Progress}
Write-Output "E4_FINISHED $Phase passed=$(@($rows|Where-Object {$_.status -eq 'PASS'}).Count)/$($rows.Count)"
