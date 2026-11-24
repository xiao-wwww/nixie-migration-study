param([int]$MaxSeconds = 900)
$ErrorActionPreference = 'Stop'
$guardRoot = Join-Path $PSScriptRoot 'host-guard'
if (Test-Path -LiteralPath $guardRoot) { throw 'A new host-guard directory is required.' }
New-Item -ItemType Directory -Path $guardRoot | Out-Null
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class NixieHostMemory {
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
try {
    while ([DateTimeOffset]::UtcNow -lt $deadline -and -not (Test-Path -LiteralPath (Join-Path $guardRoot 'stop'))) {
        $memory = [NixieHostMemory+Status]::new()
        if (-not [NixieHostMemory]::GlobalMemoryStatusEx($memory)) { throw 'Host memory query failed.' }
        $row = [ordered]@{
            observed_unix_ms = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
            available_bytes = $memory.availablePhysical
            total_bytes = $memory.totalPhysical
            monitor_pid = $PID
        } | ConvertTo-Json -Compress
        $log.WriteLine($row)
        [System.IO.File]::WriteAllText((Join-Path $guardRoot 'latest.tmp'), $row, [System.Text.UTF8Encoding]::new($false))
        Move-Item -LiteralPath (Join-Path $guardRoot 'latest.tmp') -Destination (Join-Path $guardRoot 'latest.json') -Force
        Start-Sleep -Seconds 1
    }
} finally {
    $log.Dispose()
}
Write-Output 'HOST_MEMORY_MONITOR_FINISHED'
