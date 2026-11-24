param(
 [Parameter(Mandatory=$true)][string]$LaunchFile,
 [Parameter(Mandatory=$true)][ValidatePattern('^[a-f0-9]{64}$')][string]$LaunchSha256,
 [Parameter(Mandatory=$true)][ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$WaitAttempt
)
$ErrorActionPreference='Stop'
$launchPath=(Resolve-Path -LiteralPath $LaunchFile).Path
if((Get-FileHash -LiteralPath $launchPath -Algorithm SHA256).Hash.ToLowerInvariant() -ne $LaunchSha256){throw 'Launch identity changed'}
$launch=Get-Content -LiteralPath $launchPath -Raw|ConvertFrom-Json
$runner=Join-Path $PSScriptRoot 'run_final_cohort_v1.ps1'
if((Get-FileHash -LiteralPath $runner -Algorithm SHA256).Hash.ToLowerInvariant() -ne $launch.bindings.runner.sha256){throw 'Original runner changed'}
if(Test-Path -LiteralPath (Join-Path $PSScriptRoot $launch.case_name)){throw 'Existing case preserved'}
$logPath=Join-Path $PSScriptRoot ($launch.case_name+'-host-wait-'+$WaitAttempt+'.jsonl')
$stream=[System.IO.File]::Open($logPath,[System.IO.FileMode]::CreateNew,[System.IO.FileAccess]::Write,[System.IO.FileShare]::Read)
$writer=[System.IO.StreamWriter]::new($stream,[System.Text.UTF8Encoding]::new($false));$writer.AutoFlush=$true
$deadline=[DateTimeOffset]::UtcNow.AddSeconds(180);$stableSince=$null;$ready=$false
try{
 do{
  $now=[DateTimeOffset]::UtcNow
  $available=[int64](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
  if($available -ge 6979321856){if($null -eq $stableSince){$stableSince=$now}}else{$stableSince=$null}
  $stableSeconds=if($null -eq $stableSince){0}else{($now-$stableSince).TotalSeconds}
  $ready=$stableSeconds -ge 30
  $writer.WriteLine((([ordered]@{observed=$now.ToString('o');available_bytes=$available;minimum_bytes=6979321856;stable_seconds=$stableSeconds;required_stable_seconds=30;launch_sha256=$LaunchSha256;ready=$ready;case_started=$false})|ConvertTo-Json -Compress))
  if($ready){break}
  Start-Sleep -Seconds 2
 }while([DateTimeOffset]::UtcNow -lt $deadline)
 $writer.WriteLine((([ordered]@{status=$(if($ready){'HOST_READY_CALLING_ORIGINAL_RUNNER'}else{'UNEXECUTED_HOST_NOT_READY'});time=[DateTimeOffset]::UtcNow.ToString('o');no_WSL_or_case_started_by_wait=$true})|ConvertTo-Json -Compress))
}finally{$writer.Dispose()}
if(-not $ready){Write-Output 'UNEXECUTED_HOST_NOT_READY: no WSL or case was started';exit 75}
& $runner -LaunchFile $launchPath -LaunchSha256 $LaunchSha256
