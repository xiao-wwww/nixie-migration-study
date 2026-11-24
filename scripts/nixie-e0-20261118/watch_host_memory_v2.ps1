param([int]$MaxSeconds = 900)
$ErrorActionPreference = 'Stop'
$guardRoot = Join-Path $PSScriptRoot 'host-guard-v2'
if (Test-Path -LiteralPath $guardRoot) { throw 'A new host-guard-v2 directory is required.' }
New-Item -ItemType Directory -Path $guardRoot | Out-Null
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class NixieHostMemoryV2 {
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
        $requestPath = Join-Path $guardRoot 'request.json'
        if (Test-Path -LiteralPath $requestPath) {
            $request = Get-Content -LiteralPath $requestPath -Raw | ConvertFrom-Json
            if ($request.nonce -and $request.nonce -ne $lastNonce) {
                if ($request.nonce -notmatch '^[0-9a-f]{32}$') { throw 'Invalid request nonce.' }
                $memory = [NixieHostMemoryV2+Status]::new()
                if (-not [NixieHostMemoryV2]::GlobalMemoryStatusEx($memory)) { throw 'Host memory query failed.' }
                $row = [ordered]@{
                    nonce = $request.nonce
                    observed_unix_ms = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
                    available_bytes = $memory.availablePhysical
                    total_bytes = $memory.totalPhysical
                    monitor_pid = $PID
                } | ConvertTo-Json -Compress
                $log.WriteLine($row)
                [System.IO.File]::WriteAllText((Join-Path $guardRoot 'response.tmp'), $row, [System.Text.UTF8Encoding]::new($false))
                Move-Item -LiteralPath (Join-Path $guardRoot 'response.tmp') -Destination (Join-Path $guardRoot 'response.json') -Force
                $lastNonce = $request.nonce
            }
        }
        Start-Sleep -Milliseconds 25
    }
} finally {
    $log.Dispose()
}
Write-Output 'HOST_MEMORY_MONITOR_V2_FINISHED'
