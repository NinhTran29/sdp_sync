param(
    [Parameter(Mandatory = $true)]
    [string]$Title,

    [Parameter(Mandatory = $true)]
    [string]$Message,

    [Parameter(Mandatory = $true)]
    [string]$LogPath
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$notifyIcon = New-Object System.Windows.Forms.NotifyIcon
$notifyIcon.Icon = [System.Drawing.SystemIcons]::Information
$notifyIcon.Visible = $true
$notifyIcon.BalloonTipTitle = $Title
$notifyIcon.BalloonTipText = $Message
$notifyIcon.BalloonTipIcon = [System.Windows.Forms.ToolTipIcon]::Info

$viewerScript = Join-Path $PSScriptRoot "view_sync_log.ps1"
$powerShell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$viewerArguments = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -LogPath "{1}"' -f $viewerScript, $LogPath

$context = New-Object System.Windows.Forms.ApplicationContext
$notifyIcon.add_BalloonTipClicked({
    Start-Process -FilePath $powerShell -ArgumentList $viewerArguments -WindowStyle Hidden
    $context.ExitThread()
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 15000
$timer.add_Tick({
    $timer.Stop()
    $context.ExitThread()
})
$timer.Start()

try {
    $notifyIcon.ShowBalloonTip(10000)
    [System.Windows.Forms.Application]::Run($context)
} finally {
    $timer.Dispose()
    $notifyIcon.Dispose()
}
