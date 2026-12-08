$ErrorActionPreference = "Stop"
$serviceName = "PBIEgwService"
$service = Get-Service -Name $serviceName -ErrorAction Stop

if ($service.Status -eq "Running") {
    exit 0
}

if ($service.Status -eq "StartPending") {
    $service.WaitForStatus(
        [System.ServiceProcess.ServiceControllerStatus]::Running,
        [TimeSpan]::FromSeconds(60)
    )
    exit 0
}

if ($service.Status -eq "StopPending") {
    $service.WaitForStatus(
        [System.ServiceProcess.ServiceControllerStatus]::Stopped,
        [TimeSpan]::FromSeconds(60)
    )
    $service = Get-Service -Name $serviceName
}

if ($service.Status -eq "Stopped") {
    Start-Service -Name $serviceName
    $service = Get-Service -Name $serviceName
    $service.WaitForStatus(
        [System.ServiceProcess.ServiceControllerStatus]::Running,
        [TimeSpan]::FromSeconds(60)
    )
}
