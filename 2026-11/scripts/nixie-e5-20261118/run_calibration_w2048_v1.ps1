param(
    [Parameter(Mandatory=$true)][ValidateSet('wait','global','local')][string]$Strategy,
    [Parameter(Mandatory=$true)][ValidatePattern('^e5-cohort-cal-(wait|global|local)-steady-r1-[0-9]+$')][string]$CaseName
)
$ErrorActionPreference='Stop'
$e5Local=$PSScriptRoot
$e5Wsl='/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e5-20261118'
if($CaseName -notlike ('e5-cohort-cal-'+$Strategy+'-steady-r1-*')){throw 'Case name/strategy mismatch'}
if(Test-Path -LiteralPath (Join-Path $e5Local $CaseName)){throw 'Existing case preserved'}
$expected=@{
    'e5_cohort_case_v4b.py'='d01168218313ef69a53d4f27d00eb066537cfbd5f4688103f1c21e9072356a13'
    'calibration-profile-v2-w2048-shm512.json'='5947f03072d010a755d404067386e8ae10436eb9fa957ce58517ab6c029f9249'
    'cohort-calibration-inputs-v4b.json'='8b6f5cfb4c99ac04156decb2f0f1582b9e628dece397f11f25b53762d1bd1a52'
}
foreach($entry in $expected.GetEnumerator()){
    if((Get-FileHash -LiteralPath (Join-Path $e5Local $entry.Key) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $entry.Value){throw ('Frozen launch input differs: '+$entry.Key)}
}
$outerLog=Join-Path $e5Local ($CaseName+'-outer-launch-v1.jsonl')
if(Test-Path -LiteralPath $outerLog){throw 'Existing launch history preserved'}
$outerDeadline=[DateTimeOffset]::UtcNow.AddSeconds(120)
do{
    $freeBytes=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
    $record=[ordered]@{time=[DateTimeOffset]::Now.ToString('o');available_bytes=$freeBytes;minimum_bytes=4831838208;case_started=$false}
    Add-Content -LiteralPath $outerLog -Value ($record|ConvertTo-Json -Compress)
    if($freeBytes -ge 4831838208){break}
    Start-Sleep -Seconds 2
}while([DateTimeOffset]::UtcNow -lt $outerDeadline)
if($freeBytes -lt 4831838208){throw ('Calibration pre-WSL floor: '+$freeBytes)}
Add-Content -LiteralPath $outerLog -Value (([ordered]@{time=[DateTimeOffset]::Now.ToString('o');launch_called=$true;case=$CaseName;strategy=$Strategy})|ConvertTo-Json -Compress)
& wsl.exe -d Ubuntu-22.04 -u biubiu -- /home/biubiu/nixie-test-venv/bin/python -B ($e5Wsl+'/e5_cohort_case_v4b.py') --root ('/home/biubiu/nixie-experiments/'+$CaseName) --repo /home/biubiu/nixie-experiments/e5-isolated-source-20261118-01 --build-manifest ($e5Wsl+'/build-e5-01/build-manifest.json') --source-manifest ($e5Wsl+'/build-e5-01/source-manifest.json') --host-guard-dir ($e5Wsl+'/host-guard-cohort-02') --profile ($e5Wsl+'/calibration-profile-v2-w2048-shm512.json') --input-freeze ($e5Wsl+'/cohort-calibration-inputs-v4b.json') --preload-gate ($e5Wsl+'/e5-cohort-cpu-preload-05/cpu-preload-gate.json') --phase calibration --strategy $Strategy --arrival steady --repeat 1
if($LASTEXITCODE -ne 0){throw ('Calibration controller exited '+$LASTEXITCODE)}
