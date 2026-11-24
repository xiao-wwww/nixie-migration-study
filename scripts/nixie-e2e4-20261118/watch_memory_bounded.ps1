param([ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$GuardName, [int]$MaxSeconds = 7200)
$ErrorActionPreference = 'Stop'
if (-not $GuardName) { throw 'A fresh monitor directory name is required.' }
$guardRoot = Join-Path $PSScriptRoot $GuardName
if (Test-Path -LiteralPath $guardRoot) { throw 'A new host monitor directory is required.' }
New-Item -ItemType Directory -Path $guardRoot | Out-Null
New-Item -ItemType Directory -Path (Join-Path $guardRoot 'requests') | Out-Null
New-Item -ItemType Directory -Path (Join-Path $guardRoot 'responses') | Out-Null
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class NixieHostMemoryV3 {
    [StructLayout(LayoutKind.Sequential)]
    public class Status {
        public uint length = (uint)Marshal.SizeOf(typeof(Status));
        public uint load;
        public ulong totalPhysical, availablePhysical, totalPageFile, availablePageFile;
        public ulong totalVirtual, availableVirtual, availableExtendedVirtual;
    }
    [DllImport("kernel32.dll", SetLastError=true)]
    public static extern bool GlobalMemoryStatusEx([In, Out] Status status);
}
'@
$deadline = [DateTimeOffset]::UtcNow.AddSeconds($MaxSeconds)
$log = [System.IO.StreamWriter]::new((Join-Path $guardRoot 'samples.jsonl'), $false, [System.Text.UTF8Encoding]::new($false))
$log.AutoFlush = $true
$lastNonce = ''
try {
    while ([DateTimeOffset]::UtcNow -lt $deadline -and -not (Test-Path -LiteralPath (Join-Path $guardRoot 'stop'))) {
        foreach ($requestFile in @(Get-ChildItem -LiteralPath (Join-Path $guardRoot 'requests') -Filter '*.json' -File)) {
            $requestPath = $requestFile.FullName
            $request = Get-Content -LiteralPath $requestPath -Raw | ConvertFrom-Json
            if ($request.nonce -and $request.nonce -ne $lastNonce) {
                if ($request.nonce -notmatch '^[0-9a-f]{32}$') { throw 'Invalid request nonce.' }
                $memory = [NixieHostMemoryV3+Status]::new()
                if (-not [NixieHostMemoryV3]::GlobalMemoryStatusEx($memory)) { throw 'Host memory query failed.' }
                $row = [ordered]@{
                    nonce = $request.nonce
                    observed_unix_ms = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
                    available_bytes = $memory.availablePhysical
                    total_bytes = $memory.totalPhysical
                    monitor_pid = $PID
                    memory_load_percent = $memory.load
                    available_pagefile_bytes = $memory.availablePageFile
                    total_pagefile_bytes = $memory.totalPageFile
                    vmmem_working_set_bytes = (@([System.Diagnostics.Process]::GetProcessesByName('vmmemWSL')) | Measure-Object -Property WorkingSet64 -Sum).Sum
                } | ConvertTo-Json -Compress
                $log.WriteLine($row)
                $responseTemporary = Join-Path (Join-Path $guardRoot 'responses') ($request.nonce + '.tmp')
                $responseFinal = Join-Path (Join-Path $guardRoot 'responses') ($request.nonce + '.json')
                if (Test-Path -LiteralPath $responseFinal) { throw 'Duplicate nonce response.' }
                [System.IO.File]::WriteAllText($responseTemporary, $row, [System.Text.UTF8Encoding]::new($false))
                Move-Item -LiteralPath $responseTemporary -Destination $responseFinal
                $lastNonce = $request.nonce
                Remove-Item -LiteralPath $requestPath
            }
        }
        Start-Sleep -Milliseconds 25
    }
} finally {
    $log.Dispose()
}
Write-Output 'HOST_MEMORY_MONITOR_V3_FINISHED'
