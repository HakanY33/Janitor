# Janitor vs RC Hawk — Yerel Windows 7/24 Arka Plan Watchdog
# Tekil örnek kilidi + otomatik yeniden başlatma + döngüsel log dosyası (maks 5 MB)
$ErrorActionPreference = "Continue"
$RepoDir = "C:\Users\Hakan\Desktop\Projects\Janitor"
$LogDir  = Join-Path $RepoDir "logs\scanner"
$LogFile = Join-Path $LogDir "arena_runtime.log"
$LockFile = Join-Path $LogDir "arena_watchdog.pid"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
Set-Location $RepoDir

# Zaten çalışan bir watchdog varsa ikinci kopyayı açma
if (Test-Path $LockFile) {
    $oldPid = (Get-Content $LockFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($oldPid -and (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) {
        exit 0
    }
}
$PID | Out-File -FilePath $LockFile -Encoding ascii -Force

# Eski tekli scanner süreci çalışıyorsa temizce durdur (çift VST emir önlemi)
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object {
    $_.CommandLine -match "scripts\.scanner" -or $_.CommandLine -match "scripts\.arena"
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

function Write-WatchLog([string]$msg) {
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    Add-Content -Path $LogFile -Value "[$ts] $msg" -Encoding utf8
}

$env:PYTHONUNBUFFERED = "1"
Write-WatchLog "=== Janitor Arena Watchdog basladi (PID=$PID) ==="

while ($true) {
    try {
        if ((Test-Path $LogFile) -and ((Get-Item $LogFile).Length -gt 5MB)) {
            Move-Item -Path $LogFile -Destination "$LogFile.old" -Force -ErrorAction SilentlyContinue
        }
        Write-WatchLog "Arena sureci baslatiliyor (1H Janitor Cross FullX VST + 15m RC Hawk + Web :8080 + Tunnel)..."
        & python -u -m scripts.arena --watch --serve --port 8080 --tunnel --vst-demo --full-lev --equity 10 --risk 5 --max-lev 5 --max-pos 4 --min-vol 500000 --hawk-top 50 *>> $LogFile
        Write-WatchLog "Arena sureci cikis kodu=$LASTEXITCODE ile durdu; 15 sn sonra otomatik yeniden baslatilacak."
    } catch {
        Write-WatchLog "Watchdog hatasi: $_"
    }
    Start-Sleep -Seconds 15
}
