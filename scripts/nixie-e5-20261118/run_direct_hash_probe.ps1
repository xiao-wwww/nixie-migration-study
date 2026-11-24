$ErrorActionPreference='Stop'
$artifactRoot=$PSScriptRoot
$outputRoot=Join-Path $artifactRoot 'direct-hash-probe-01'
if(Test-Path -LiteralPath $outputRoot){throw 'Immutable probe output already exists'}
New-Item -ItemType Directory -Path $outputRoot | Out-Null
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class NixieDirectHashMemory {
 [StructLayout(LayoutKind.Sequential)] public struct Status {
  public uint length,load;
  public ulong totalPhys,availPhys,totalPageFile,availPageFile,totalVirtual,availVirtual,availExtendedVirtual;
 }
 [DllImport("kernel32.dll",SetLastError=true)] static extern bool GlobalMemoryStatusEx(ref Status s);
 public static Status Read(){var s=new Status();s.length=(uint)Marshal.SizeOf<Status>();if(!GlobalMemoryStatusEx(ref s))throw new Exception("GlobalMemoryStatusEx failed");return s;}
}
'@
function Read-HostMemory {
 $memory=[NixieDirectHashMemory]::Read()
 $vms=@(Get-Process -Name 'vmmemWSL' -ErrorAction SilentlyContinue | ForEach-Object { @{pid=$_.Id;working_set_bytes=$_.WorkingSet64} })
 return @{observed_utc=[DateTime]::UtcNow.ToString('o');available_bytes=$memory.availPhys;total_bytes=$memory.totalPhys;available_pagefile_bytes=$memory.availPageFile;vmmem=$vms;diagnostic_only=$true}
}
$before=Read-HostMemory
$before | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $outputRoot 'windows-before.json')
$wslArtifact='/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-e5-20261118'
$begin=[DateTime]::UtcNow.ToString('o')
& wsl.exe -d Ubuntu-22.04 -u biubiu --exec /usr/bin/python3 -B ($wslArtifact+'/direct_sha256_probe.py') --input-freeze ($wslArtifact+'/e5-cohort-cpu-preload-04/input-freeze.json') --output ($wslArtifact+'/direct-hash-probe-01/direct-result.json') 2>&1 | Tee-Object -FilePath (Join-Path $outputRoot 'execution.log')
$code=$LASTEXITCODE
$after=Read-HostMemory
$after | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $outputRoot 'windows-after.json')
$report=@{schema='e5-direct-hash-host-diagnostic-v1';status=$(if($code -eq 0){'PASS'}else{'FAIL'});exit_code=$code;begin_utc=$begin;end_utc=[DateTime]::UtcNow.ToString('o');before=$before;after=$after;available_delta_bytes=([decimal]$after.available_bytes-[decimal]$before.available_bytes);scope='Windows before/after only; includes WSL startup and unrelated host activity. No GPU/daemon, cache eviction, forced shutdown or settings change.'}
$report | ConvertTo-Json -Depth 7 | Set-Content -LiteralPath (Join-Path $outputRoot 'host-result.json')
$report | ConvertTo-Json -Depth 4
exit $code
