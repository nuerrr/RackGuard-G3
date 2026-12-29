param([string]$Port)
$ErrorActionPreference = 'Stop'

$runtime = Join-Path $PSScriptRoot '..\03 Software\RackGuard-Team'
$python = Join-Path $runtime 'runtime\python\python.exe'
if (!(Test-Path -LiteralPath $python)) { throw 'Extract the Windows release to get the RackGuard runtime.' }
$state = & $python -B (Join-Path $runtime 'state_paths.py') --live-dir
if ($LASTEXITCODE -ne 0) { throw 'Could not find the RackGuard live profile.' }
$configPath = Join-Path $state '.env'
if (!(Test-Path -LiteralPath $configPath)) { throw 'Start Live USB first.' }

$config = @{}
foreach ($line in [IO.File]::ReadLines($configPath)) {
    if ($line -match '^([A-Z0-9_]+)=(.*)$') { $config[$Matches[1]] = $Matches[2] }
}
if ($config.RACKGUARD_MODE -ne 'live' -or !$config.INFLUX_TOKEN) { throw 'This reader needs a Live profile.' }

if (!$Port) {
    Get-CimInstance Win32_PnPEntity -Filter "PNPClass='Ports'" |
        Select-Object -ExpandProperty Name
    Write-Host 'Choose the USB serial port for the Rack 1 ESP32 from the list above.'
    $Port = Read-Host 'Port (example COM6)'
}
$Port = $Port.Trim().ToUpperInvariant()
if ($Port -notmatch '^COM[1-9]\d*$') { throw 'Enter a COM port such as COM6.' }

$bucket = $config.INFLUX_BUCKET
if (!$bucket) { $bucket = 'serverroom' }
$url = 'http://127.0.0.1:' + [int]$config.INFLUX_HOST_PORT +
    '/api/v2/write?org=zewail&bucket=' + [Uri]::EscapeDataString($bucket) + '&precision=ms'
$headers = @{Authorization = 'Token ' + $config.INFLUX_TOKEN}
$bridgeLog = Join-Path $state 'native-logs\bridge.log'
$numberFields = @('inlet_c','outlet_c','hum','fan_rpm','backup_rpm','fan_w',
    'power_w','bus_v','fan_pwm','sound_db','sound_dev_db','hf_db','hf_dev_db','state')
$integerFields = @('fan_run','backup_run','sound_abnormal','door','door_front','door_rear',
    'sensor_fault','fan_failed','backup_on','backup_failed','seq')

function ConvertTo-RackGuardFields($Sample) {
    foreach ($name in $numberFields + $integerFields) {
        $value = $Sample.$name
        if ($value -is [bool]) { $value = [int]$value }
        if ($value -isnot [int] -and $value -isnot [long] -and $value -isnot [double]) { continue }
        $value = [double]$value
        if ([double]::IsNaN($value) -or [double]::IsInfinity($value)) { continue }
        if ($name -in @('fan_rpm','backup_rpm') -and ($value -lt 0 -or $value -gt 10000)) { continue }
        if ($name -in $integerFields) { '{0}={1}i' -f $name, [long]$value }
        else { '{0}={1}' -f $name, $value.ToString('R', [Globalization.CultureInfo]::InvariantCulture) }
    }
}

function Test-RecentRackGuardMqtt {
    if (!(Test-Path -LiteralPath $bridgeLog)) { return $false }
    $latest = Get-Content -LiteralPath $bridgeLog -Tail 200 -ErrorAction SilentlyContinue |
        Select-String '\bstored rack_01\b' | Select-Object -Last 1
    if ($latest -and $latest.Line -match '^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})') {
        $received = [datetime]::ParseExact($Matches[1], 'yyyy-MM-dd HH:mm:ss',
            [Globalization.CultureInfo]::InvariantCulture)
        return $received -gt (Get-Date).AddSeconds(-25)
    }
    return $false
}

Write-Host "Listening for Rack 1 on $Port at 115200. Leave Live USB open. Ctrl+C stops this reader."
$serial = New-Object IO.Ports.SerialPort $Port, 115200
$serial.DtrEnable = $false
$serial.RtsEnable = $false
$lastFrame = ''
$reopened = $false
try {
    while ($true) {
        if (!$serial.IsOpen) {
            try {
                $serial.Open()
                $serial.DiscardInBuffer()
            } catch {
                Write-Host "Waiting for $Port. Check the cable and close any Serial Monitor."
                Start-Sleep -Seconds 3
                continue
            }
            $partial = ''
            $lastBytes = Get-Date
            Write-Host "Opened $Port."
        }
        try { $chunk = $serial.ReadExisting() } catch {
            $serial.Close()
            Start-Sleep -Seconds 2
            continue
        }
        if (!$chunk) {
            if (!$reopened -and (Get-Date) -gt $lastBytes.AddSeconds(17)) {
                $reopened = $true
                Write-Host 'No serial input. Reopening the listener once.'
                $serial.Close()
                Start-Sleep -Seconds 1
            }
            Start-Sleep -Milliseconds 200
            continue
        }
        $lastBytes = Get-Date
        $lines = ($partial + $chunk).Split([char]10)
        $partial = $lines[-1]
        if ($partial.Length -gt 4096) { $partial = '' }
        for ($index = 0; $index -lt $lines.Length - 1; $index++) {
            $line = $lines[$index].Trim()
            if (!$line.StartsWith('{') -or $line.Length -gt 4096) { continue }
            try { $sample = ConvertFrom-Json -InputObject $line } catch { continue }
            if ($sample.node -cne 'RACK-01' -or $sample.simulated -or $sample.buffered -or
                $null -eq $sample.seq -or $null -eq $sample.boot) { continue }
            $frame = "$($sample.boot)/$($sample.seq)"
            if ($frame -eq $lastFrame) { continue }
            $reopened = $false
            $lastFrame = $frame
            if (Test-RecentRackGuardMqtt) { continue }
            $fields = @(ConvertTo-RackGuardFields $sample)
            if ($fields.Count -eq 0) { continue }
            $timestamp = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
            $body = "telemetry,node=rack_01,source=usb_bench $($fields -join ',') $timestamp" +
                "`nstatus,node=rack_01,source=usb_bench online=1i $timestamp"
            try {
                Invoke-WebRequest -Uri $url -Method Post -Headers $headers -ContentType 'text/plain' -Body $body -TimeoutSec 5 -UseBasicParsing | Out-Null
                Write-Host "$(Get-Date -Format 'HH:mm:ss') Rack 1 USB reading saved (sample $($sample.seq))."
            } catch {
                Write-Host 'Could not save the sample. Check that RackGuard Live is running.'
            }
        }
    }
} finally {
    $serial.Dispose()
}
