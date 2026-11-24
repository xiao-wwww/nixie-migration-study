param(
 [ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$BatchName='e4-formal-01',
 [Parameter(Mandatory=$true)][ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$ContinuationName
)
$ErrorActionPreference='Stop';$utf8=[System.Text.UTF8Encoding]::new($false)
$batchRoot=Join-Path $PSScriptRoot $BatchName
$designPath=Join-Path $batchRoot 'design.json';$progressPath=Join-Path $batchRoot 'progress.json'
$continuationRoot=Join-Path $batchRoot $ContinuationName
if(Test-Path -LiteralPath $continuationRoot){throw 'A new continuation directory is required'}
function Hash-File([string]$path){(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()}
function Json([string]$path){Get-Content -LiteralPath $path -Raw|ConvertFrom-Json}
function Wsl-Path([string]$path){
 $absolute=[System.IO.Path]::GetFullPath($path)
 if($absolute -notmatch '^([A-Za-z]):\\(.*)$'){throw 'Expected drive path'}
 return '/mnt/'+$Matches[1].ToLowerInvariant()+'/'+$Matches[2].Replace('\','/')
}
function Canonical-Row($row){$row|ConvertTo-Json -Depth 30 -Compress}
$allowedSceneCodes=@('V2_SLOW_PREFLIGHT_ENTERED_FINAL_FAST_POLL_WINDOW','V2_SLOW_RESOURCE_QUERY_OVERLAPS_FAST_DISPATCH_WINDOW',
 'V2_BOUNDED_REQUEST_OUTSIDE_20MS_COVERAGE','TRANSFER_COMPLETED_AFTER_FIXED_OBSERVATION_WINDOW','A_REQUESTS_INCOMPLETE_AT_FIXED_WINDOW')
$lock=[System.IO.File]::Open((Join-Path $batchRoot 'continuation.lock'),[System.IO.FileMode]::OpenOrCreate,[System.IO.FileAccess]::ReadWrite,[System.IO.FileShare]::None)
$startedLoop=$false;$rows=@();$existingRows=@{};$lastProgressHash=$null;$manifestHash=$null;$manifestPath=$null
try{
 New-Item -ItemType Directory -Path $continuationRoot|Out-Null
 # Exact original bytes precede every decision or progress mutation.
 [System.IO.File]::WriteAllBytes((Join-Path $continuationRoot 'original-progress.json'),[System.IO.File]::ReadAllBytes($progressPath))
 [System.IO.File]::WriteAllBytes((Join-Path $continuationRoot 'original-design.json'),[System.IO.File]::ReadAllBytes($designPath))
 $originalProgressHash=Hash-File (Join-Path $continuationRoot 'original-progress.json')
 $designHash=Hash-File (Join-Path $continuationRoot 'original-design.json')
 if((Hash-File $progressPath) -ne $originalProgressHash -or (Hash-File $designPath) -ne $designHash){throw 'Original batch changed while being snapshotted'}
 $lastProgressHash=$originalProgressHash;$selfHash=Hash-File $PSCommandPath
 $design=Json $designPath;$progress=Json $progressPath
 if($design.schema -ne 'e4-batch-v1' -or $design.phase -ne 'formal' -or $design.planned_runs -ne 135 -or $progress.phase -ne 'formal' -or $progress.planned -ne 135){throw 'The original 135-cell formal matrix is required'}
 if($design.pre_wsl_start_floor_bytes -ne 4831838208 -or $design.inside_case_start_floor_bytes -ne 4294967296){throw 'Original host resource floors differ'}
 $cases=@($design.cases)
 if($cases.Count -ne 135 -or @($cases.case_id|Select-Object -Unique).Count -ne 135 -or @($progress.rows).Count -ne 135){throw 'Original denominator/identities differ'}
 $rows=@($progress.rows|ForEach-Object {$r=[ordered]@{};foreach($p in $_.PSObject.Properties){$r[$p.Name]=$p.Value};$r})
 $rowById=@{};$caseById=@{};$previousCaseIds=@();$pendingIds=@();$existingReceipts=@()
 for($i=0;$i -lt 135;$i++){
  $case=$cases[$i];$row=$rows[$i]
  if($case.case_id -notmatch '^b(16|256|1024)-(compute|memory|intermittent)-r[1-5]-(control|global|local)$' -or $case.phase -ne 'formal' -or $row.case_id -ne $case.case_id -or $row.root_name -ne "resume-$BatchName-$($case.case_id)" -or $case.root -ne "../$($row.root_name)"){throw 'Case order/root identity differs from original design'}
  $rowById[$case.case_id]=$row;$caseById[$case.case_id]=$case
  if($row.Contains('started_at')){
   if($row.status -notin @('PASS','NOT_COVERED')){throw "Existing attempted case is not a completed safe outcome: $($case.case_id)"}
   $existingRows[$case.case_id]=Canonical-Row $row;$previousCaseIds+=@($case.case_id)
  }else{
   if($row.status -ne 'UNEXECUTED' -or $row.Contains('argv') -or $row.Contains('exit_code') -or $row.Contains('finished_at')){throw "Ambiguous attempted/nonattempted state: $($case.case_id)"}
   if(Test-Path -LiteralPath (Join-Path $PSScriptRoot $row.root_name)){throw "An unattempted case already has a mirror: $($case.case_id)"}
   if(Test-Path -LiteralPath (Join-Path $batchRoot ($case.case_id+'.log'))){throw "An unattempted case already has a launch log: $($case.case_id)"}
   $pendingIds+=@($case.case_id)
  }
 }
 if($previousCaseIds.Count -ne $progress.attempted -or @($rows|Where-Object {$_.status -eq 'PASS'}).Count -ne $progress.passed -or @($rows|Where-Object {$_.status -eq 'NOT_COVERED'}).Count -ne $progress.not_covered -or $progress.failed -ne 0){throw 'Existing progress counters or failures differ'}
 $firstArgv=@($rowById[$previousCaseIds[0]].argv);$guardIndex=[Array]::IndexOf($firstArgv,'--host-guard-dir')
 if($guardIndex -lt 0){throw 'Original host guard argv is absent'}
 $guard=$firstArgv[$guardIndex+1]
 $mount=Wsl-Path $PSScriptRoot;$Controller='e4_case_v2.py';$Worker='e4_worker.py';$Checker='e4_independent_checker_v2.py';$Phase='formal'
 $config=$design.configuration;$Grid=$config.grid;$Threads=$config.threads;$Iterations=$config.iterations;$MemoryPasses=$config.memory_passes;$Shmem=$config.shmem
 $CalibrationBatchName=$design.calibration_batch
 if($CalibrationBatchName -ne 'e4-calibration-02'){throw 'The original calibration-02 reference is required'}
 $build=Json (Join-Path $PSScriptRoot 'build-bounded-01/build-manifest.json')
 $originalInputs=[ordered]@{}
 foreach($p in $design.frozen_files.PSObject.Properties){$originalInputs[$p.Name]=$p.Value}
 foreach($name in @($Controller,$Worker,$Checker,'e4-timing-policy-v2.json','e3_independent_checker.py','build-bounded-01/build-manifest.json','core-bounded-source-review/source-manifest.json','run_e4_batch_v2.ps1')){
  if(-not $originalInputs.Contains($name)){throw "Original frozen input missing: $name"}
 }
 $prerequisiteInputs=[ordered]@{}
 $prerequisites=@($design.prerequisites.e3)+@($design.prerequisites.size_calibrations.PSObject.Properties|ForEach-Object {$_.Value})
 foreach($receipt in $prerequisites){$path=[System.IO.Path]::GetFullPath((Join-Path $batchRoot $receipt.path));$prerequisiteInputs[$path]=$receipt.sha256}
 function Assert-Frozen{
  if((Hash-File $PSCommandPath) -ne $selfHash -or (Hash-File $designPath) -ne $designHash){throw 'Continuation or original design changed'}
  if($manifestHash -and (Hash-File $manifestPath) -ne $manifestHash){throw 'Frozen continuation manifest changed'}
  foreach($name in $originalInputs.Keys){if((Hash-File (Join-Path $PSScriptRoot $name)) -ne $originalInputs[$name]){throw "Original frozen input changed: $name"}}
  foreach($path in $prerequisiteInputs.Keys){if((Hash-File $path) -ne $prerequisiteInputs[$path]){throw "Original prerequisite changed: $path"}}
 }
 function Case-Arguments($case,$row){
  $arguments=@('-d','Ubuntu-22.04','-u','biubiu','--','env','PYTHONDONTWRITEBYTECODE=1','/home/biubiu/nixie-test-venv/bin/python','-B',"$mount/$Controller",'--phase',$Phase,'--mode',$case.mode,'--size-mib',[string]$case.size_mib,'--repeat',[string]$case.repeat,'--a-kind',$case.a_kind,'--root',('/home/biubiu/nixie-experiments/'+$row.root_name),'--repo',$build.source_root,'--build-manifest',"$mount/build-bounded-01/build-manifest.json",'--host-guard-dir',$guard,'--shmem',$Shmem,'--grid',[string]$Grid,'--iterations',[string]$Iterations,'--memory-passes',[string]$MemoryPasses)
  if($case.mode -ne 'control'){$arguments+=@('--reference-root',('/home/biubiu/nixie-experiments/resume-'+$BatchName+'-'+$case.reference_case_id))}
  $arguments+=@('--threads',[string]$Threads,'--e3-gate',"$mount/e3-formal-01/independent-batch-audit.json",'--e3-manifest',"$mount/e3-formal-01/design.json")
  $calibrationCase="resume-$CalibrationBatchName-b$($case.size_mib)-$($case.a_kind)-r1-$($case.mode)"
  $arguments+=@('--calibration-root',('/home/biubiu/nixie-experiments/'+$calibrationCase),'--calibration-gate',"$mount/$CalibrationBatchName/size-$($case.size_mib)-calibration.json",'--calibration-manifest',"$mount/$CalibrationBatchName/design.json")
  return $arguments
 }
 function Check-Completed($case,$row){
  $root=Join-Path $PSScriptRoot $row.root_name;$completion=Json (Join-Path $root 'completion.json');$validation=Json (Join-Path $root 'validation.json');$caseDesign=Json (Join-Path $root 'design.json')
  if($row.exit_code -ne 0 -or $completion.status -ne 'PASS' -or $completion.workload_status -ne 'PASS' -or $completion.resource_status -ne 'PASS' -or $completion.cleanup.status -ne 'PASS' -or @($completion.cleanup.remaining_daemons).Count -ne 0 -or $completion.cleanup.shm_name_exists -ne $false){throw "Execution/resource/cleanup failure: $($case.case_id)"}
  if(@($completion.exit_codes.PSObject.Properties).Count -ne 2 -or $completion.exit_codes.A -ne 0 -or $completion.exit_codes.B -ne 0){throw "Worker exit failure: $($case.case_id)"}
  if($validation.status -notin @('PASS','NOT_COVERED') -or @($validation.errors).Count -ne 0 -or $completion.validation_status -ne $validation.status -or $row.status -ne $validation.status){throw "Validation hard failure or inconsistent status: $($case.case_id)"}
  $missing=@($validation.missing)
  if(($validation.status -eq 'PASS' -and $missing.Count -ne 0) -or ($validation.status -eq 'NOT_COVERED' -and ($missing.Count -eq 0 -or @($missing|Where-Object {$_.code -notin $allowedSceneCodes}).Count -gt 0))){throw "Unclassified missing evidence; refuse continuation: $($case.case_id)"}
  foreach($key in @('phase','mode','size_mib','repeat','seed')){if($validation.$key -ne $case.$key -or $caseDesign.$key -ne $case.$key){throw "Completed case identity mismatch: $($case.case_id) $key"}}
  if($validation.a_kind -ne $case.a_kind -or $caseDesign.A.kind -ne $case.a_kind){throw 'Completed A workload identity differs'}
  foreach($item in @(@('controller',$Controller),@('worker',$Worker),@('checker',$Checker))){if($caseDesign.script_sha256.($item[0]) -ne $originalInputs[$item[1]]){throw 'Completed frozen script identity differs'}}
  $completionHash=Hash-File (Join-Path $root 'completion.json')
  if($row.completion_sha256 -ne $completionHash){throw "Completed evidence changed: $($case.case_id)"}
  return [ordered]@{case_id=$case.case_id;status=$validation.status;completion_sha256=$completionHash;validation_sha256=(Hash-File (Join-Path $root 'validation.json'));design_sha256=(Hash-File (Join-Path $root 'design.json'));missing_codes=@($missing|ForEach-Object {$_.code})}
 }
 Assert-Frozen
 foreach($id in $previousCaseIds){
  $row=$rowById[$id];$expectedArgv=@('wsl.exe')+@(Case-Arguments $caseById[$id] $row)
  if((@($row.argv)-join [char]0) -cne ($expectedArgv-join [char]0)){throw "Original argv differs from unchanged formal construction: $id"}
  $existingReceipts+=@(Check-Completed $caseById[$id] $row)
 }
 $invalidAtStart=@($pendingIds|Where-Object {$c=$caseById[$_];$c.mode -ne 'control' -and $existingRows.ContainsKey($c.reference_case_id) -and $rowById[$c.reference_case_id].status -ne 'PASS'})
 $manifest=[ordered]@{schema='e4-formal-continuation-v1';created_at=[DateTimeOffset]::Now.ToString('o');batch=$BatchName;continuation=$ContinuationName;
  continuation_script_sha256=$selfHash;original_design_sha256=$designHash;original_progress_sha256=$originalProgressHash;original_frozen_files=$originalInputs;
  original_denominator=135;existing_attempted_ids=$previousCaseIds;remaining_ids_in_original_order=$pendingIds;invalid_reference_ids_at_start=$invalidAtStart;
  initially_executable_remaining_ids=@($pendingIds|Where-Object {$_ -notin $invalidAtStart});existing_completed_evidence=$existingReceipts;
  original_host_guard=$guard;calibration_batch=$CalibrationBatchName;pre_wsl_start_floor_bytes=4831838208;inside_case_start_floor_bytes=4294967296;
  allowed_scene_missing_codes=$allowedSceneCodes;
  rules=@('Never rerun or modify any attempted case or its existing progress row.','Keep original design, frozen scripts, case order, argv, seeds, resources, timing and denominator.','A control NOT_COVERED leaves its global/local dependents UNEXECUTED with INVALID_REFERENCE, then continues other original cells.','A noncontrol scene-only NOT_COVERED remains recorded and does not stop unrelated cells.','Any execution, resource, identity, numerical, protocol, cleanup, unknown status or unclassified missing-evidence failure stops.','No retry, replacement sampling, parameter changes, monitor restart, forced WSL shutdown or GPU parallelism.')}
 $manifestPath=Join-Path $continuationRoot 'continuation-manifest.json'
 [System.IO.File]::WriteAllText($manifestPath,($manifest|ConvertTo-Json -Depth 30),$utf8);$manifestHash=Hash-File $manifestPath
 function Save-Progress{
  foreach($id in $existingRows.Keys){if((Canonical-Row $rowById[$id]) -cne $existingRows[$id]){throw "An original attempted row was changed: $id"}}
  if((Hash-File $progressPath) -ne $script:lastProgressHash){throw 'Concurrent progress writer detected'}
  $updated=[ordered]@{phase='formal';planned=135;attempted=@($rows|Where-Object {$_.Contains('started_at')}).Count;
   passed=@($rows|Where-Object {$_.status -eq 'PASS'}).Count;not_covered=@($rows|Where-Object {$_.status -eq 'NOT_COVERED'}).Count;
   failed=@($rows|Where-Object {$_.status -like 'FAIL*'}).Count;unexecuted=@($rows|Where-Object {$_.status -eq 'UNEXECUTED'}).Count;
   continuation_manifest="$ContinuationName/continuation-manifest.json";continuation_manifest_sha256=$manifestHash;rows=$rows}
  $text=$updated|ConvertTo-Json -Depth 30;$temporary=Join-Path $batchRoot ($ContinuationName+'.progress.tmp')
  [System.IO.File]::WriteAllText($temporary,$text,$utf8);[System.IO.File]::Replace($temporary,$progressPath,$null)
  $script:lastProgressHash=Hash-File $progressPath
  [System.IO.File]::WriteAllText((Join-Path $continuationRoot 'progress.json'),$text,$utf8)
 }
 $startedLoop=$true
 foreach($id in $pendingIds){
  $case=$caseById[$id];$row=$rowById[$id]
  if($row.status -ne 'UNEXECUTED' -or $row.Contains('started_at')){throw "Pending case was already attempted: $id"}
  Assert-Frozen
  if($row.eligibility -ne 'ELIGIBLE'){continue}
  if($case.mode -ne 'control'){
   $ref=$rowById[$case.reference_case_id]
   if(-not $ref -or $ref.status -ne 'PASS'){
    if(-not $ref -or $ref.status -ne 'NOT_COVERED'){throw "Unexpected reference state: $id"}
    $null=Check-Completed $caseById[$case.reference_case_id] $ref
    $row['eligibility']='INVALID_REFERENCE';$row['unexecuted_reason']='Original same-repeat control is scene-only NOT_COVERED; no replacement reference permitted';$row['invalid_reference_case_id']=$case.reference_case_id
    Save-Progress;Write-Output "E4_SKIP $id INVALID_REFERENCE";continue
   }
   $null=Check-Completed $caseById[$case.reference_case_id] $ref
  }
  if((Test-Path -LiteralPath (Join-Path $PSScriptRoot $row.root_name)) -or (Test-Path -LiteralPath (Join-Path $batchRoot ($id+'.log')))){throw "New target already exists: $id"}
  Start-Sleep -Seconds 5;$deadline=[DateTimeOffset]::UtcNow.AddSeconds(120)
  do{$free=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024;if($free -ge 4831838208 -or [DateTimeOffset]::UtcNow -ge $deadline){break};Start-Sleep -Seconds 5}while($true)
  if($free -lt 4831838208){$row.status='FAIL_NOT_RUN_HOST_RESOURCE';Save-Progress;break}
  Assert-Frozen;$row.status='RUNNING';$row['started_at']=[DateTimeOffset]::Now.ToString('o');$row['windows_before_bytes']=$free;$row['continuation']=$ContinuationName
  $arguments=@(Case-Arguments $case $row);$row['argv']=@('wsl.exe')+$arguments;Save-Progress;Write-Output "E4_RESUME_START $id"
  & wsl.exe @arguments *> (Join-Path $batchRoot ($id+'.log'))
  $row['exit_code']=$LASTEXITCODE;$row['finished_at']=[DateTimeOffset]::Now.ToString('o');$row.status='FAIL_MISSING_COMPLETION'
  $completionPath=Join-Path $PSScriptRoot ($row.root_name+'/completion.json')
  if(Test-Path -LiteralPath $completionPath){
   $completion=Json $completionPath;$row['completion_sha256']=Hash-File $completionPath;$row['validation_status']=$completion.validation_status;$row['cleanup_status']=$completion.cleanup.status
   if($row.exit_code -eq 0 -and $completion.status -eq 'PASS' -and $completion.cleanup.status -eq 'PASS' -and $completion.validation_status -in @('PASS','NOT_COVERED')){$row.status=$completion.validation_status}else{$row.status='FAIL'}
  }
  Save-Progress
  if($row.status -notin @('PASS','NOT_COVERED')){Write-Output "E4_RESUME_STOP $id $($row.status)";break}
  try{$null=Check-Completed $case $row}catch{$row.status='FAIL_EVIDENCE_CHECK';Save-Progress;throw}
  Write-Output "E4_RESUME_RESULT $id $($row.status)"
 }
 Assert-Frozen
}catch{
 if(Test-Path -LiteralPath $continuationRoot){[System.IO.File]::WriteAllText((Join-Path $continuationRoot 'continuation-error.txt'),$_.ToString(),$utf8)}
 Write-Output "E4_RESUME_ERROR $_";throw
}finally{
 try{if($startedLoop){Save-Progress}}finally{$lock.Dispose()}
}
Write-Output "E4_RESUME_FINISHED passed=$(@($rows|Where-Object {$_.status -eq 'PASS'}).Count)/135"
