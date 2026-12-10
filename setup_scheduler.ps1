# =============================================================
# setup_scheduler.ps1
# Chay bang: Chuot phai → "Run with PowerShell" (Run as Administrator)
# Tac dung: Dang ky 2 Scheduled Task cho SDP sync
# - Doi soat ticket dang mo moi 30 phut tu 07:30 den 16:30
# - Incremental moi 2 phut tu 08:00 den 17:00 moi ngay
# =============================================================
param(
    [switch]$NoPause
)

$ErrorActionPreference = "Stop"

$syncLauncher = Join-Path $PSScriptRoot "scripts\run_scheduled_sync.ps1"
$powerShell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$gatewayScript = Join-Path $PSScriptRoot "scripts\ensure_gateway_running.ps1"

# Keep the On-premises data gateway available after reboot or service failure.
$gatewayService = Get-Service -Name "PBIEgwService" -ErrorAction SilentlyContinue
if ($gatewayService) {
    Set-Service -Name "PBIEgwService" -StartupType Automatic
    if ($gatewayService.Status -ne "Running") {
        Start-Service -Name "PBIEgwService"
    }

    & sc.exe failure PBIEgwService reset= 86400 actions= restart/60000/restart/60000/restart/60000 | Out-Null
    & sc.exe failureflag PBIEgwService 1 | Out-Null

    $gatewayAction = New-ScheduledTaskAction `
        -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
        -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$gatewayScript`""
    $gatewayDailyTrigger = New-ScheduledTaskTrigger -Daily -At "00:00"
    $gatewayDailyTrigger.Repetition = New-CimInstance `
        -ClientOnly `
        -Namespace "Root/Microsoft/Windows/TaskScheduler" `
        -ClassName "MSFT_TaskRepetitionPattern" `
        -Property @{
            Interval = "PT5M"
            Duration = "PT24H"
            StopAtDurationEnd = $false
        }
    $gatewayTriggers = @(
        (New-ScheduledTaskTrigger -AtStartup)
        $gatewayDailyTrigger
    )
    $gatewaySettings = New-ScheduledTaskSettingsSet `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) `
        -MultipleInstances IgnoreNew `
        -StartWhenAvailable `
        -WakeToRun `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries
    $gatewayPrincipal = New-ScheduledTaskPrincipal `
        -UserId "SYSTEM" `
        -LogonType ServiceAccount `
        -RunLevel Highest

    Register-ScheduledTask `
        -TaskName "SDP_Gateway_KeepAlive" `
        -Action $gatewayAction `
        -Trigger $gatewayTriggers `
        -Settings $gatewaySettings `
        -Principal $gatewayPrincipal `
        -Description "Ensure the On-premises data gateway service stays running" `
        -Force | Out-Null
    Write-Host "Da tao: SDP_Gateway_KeepAlive"
} else {
    Write-Warning "Khong tim thay PBIEgwService; bo qua task giu Gateway."
}

$reconcileAction = New-ScheduledTaskAction `
    -Execute $powerShell `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$syncLauncher`" -Mode reconcile"
$idAuditAction = New-ScheduledTaskAction `
    -Execute $powerShell `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$syncLauncher`" -Mode audit"
$incAction = New-ScheduledTaskAction `
    -Execute $powerShell `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$syncLauncher`" -Mode incremental"

$settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit   (New-TimeSpan -Hours 2) `
    -MultipleInstances    IgnoreNew `
    -StartWhenAvailable   `
    -DisallowHardTerminate:$false

$idAuditTrigger = New-ScheduledTaskTrigger -Daily -At "07:00"
Register-ScheduledTask `
    -TaskName   "SDP_Sync_ID_Audit_0700" `
    -Action     $idAuditAction `
    -Trigger    $idAuditTrigger `
    -Settings   $settings `
    -RunLevel   Highest `
    -Description "SDP Sync - compare complete ticket ID sets daily" `
    -Force | Out-Null
Write-Host "Da tao: SDP_Sync_ID_Audit_0700"

# ------------------------------------------------------------------
# Task 1: Doi soat ticket dang mo moi 30 phut
# ------------------------------------------------------------------
$reconcileTrigger = New-ScheduledTaskTrigger -Daily -At "07:30"
$reconcileTrigger.Repetition = New-CimInstance `
    -ClientOnly `
    -Namespace "Root/Microsoft/Windows/TaskScheduler" `
    -ClassName "MSFT_TaskRepetitionPattern" `
    -Property @{
        Interval = "PT30M"
        Duration = "PT9H"
        StopAtDurationEnd = $true
    }
Unregister-ScheduledTask -TaskName "SDP_Sync_Daily_0700" -Confirm:$false -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "SDP_Sync_Daily_0730" -Confirm:$false -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "SDP_Sync_Full_0730" -Confirm:$false -ErrorAction SilentlyContinue

Register-ScheduledTask `
    -TaskName   "SDP_Sync_Reconcile_0730" `
    -Action     $reconcileAction `
    -Trigger    $reconcileTrigger `
    -Settings   $settings `
    -RunLevel   Highest `
    -Description "SDP Sync - refresh active tickets every 30 min from 07:30" `
    -Force | Out-Null
Write-Host "Da tao: SDP_Sync_Reconcile_0730"

# ------------------------------------------------------------------
# Task 2: Incremental moi 2 phut tu 08:00 - 17:00 hang ngay
# ------------------------------------------------------------------
$incTrigger = New-ScheduledTaskTrigger -Daily -At "08:00"
$incTrigger.Repetition = New-CimInstance `
    -ClientOnly `
    -Namespace "Root/Microsoft/Windows/TaskScheduler" `
    -ClassName "MSFT_TaskRepetitionPattern" `
    -Property @{
        Interval = "PT2M"
        Duration = "PT9H"
        StopAtDurationEnd = $true
    }

Unregister-ScheduledTask -TaskName "SDP_Sync_Every5Min" -Confirm:$false -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "SDP_Sync_Every15Min" -Confirm:$false -ErrorAction SilentlyContinue

Register-ScheduledTask `
    -TaskName   "SDP_Sync_Incremental_2Min" `
    -Action     $incAction `
    -Trigger    $incTrigger `
    -Settings   $settings `
    -RunLevel   Highest `
    -Description "SDP Sync - incremental every 2 min from 08:00 to 17:00" `
    -Force | Out-Null
Write-Host "✅ Da tao: SDP_Sync_Incremental_2Min"

# ------------------------------------------------------------------
# Ket qua
# ------------------------------------------------------------------
Write-Host ""
Write-Host "=== Tat ca Tasks da dang ky ==="
Get-ScheduledTask | Where-Object { $_.TaskName -like "SDP_Sync*" } |
    Select-Object TaskName, State |
    Format-Table -AutoSize

Write-Host ""
if ($NoPause) {
    Write-Host "Hoan thanh!"
} else {
    Write-Host "Hoan thanh! Nhan Enter de dong cua so..."
    Read-Host
}
