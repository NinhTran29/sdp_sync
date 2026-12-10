param(
    [Parameter(Mandatory = $true)]
    [string]$LogPath
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$maxLines = 2000
$form = New-Object System.Windows.Forms.Form
$form.Text = "SDP Sync - Nhật ký (mới nhất ở trên)"
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
$form.Size = New-Object System.Drawing.Size(1100, 720)
$form.MinimumSize = New-Object System.Drawing.Size(700, 400)

$toolbar = New-Object System.Windows.Forms.Panel
$toolbar.Dock = [System.Windows.Forms.DockStyle]::Top
$toolbar.Height = 38

$refreshButton = New-Object System.Windows.Forms.Button
$refreshButton.Text = "Tải lại"
$refreshButton.Dock = [System.Windows.Forms.DockStyle]::Left
$refreshButton.Width = 90

$description = New-Object System.Windows.Forms.Label
$description.Text = "Hiển thị $maxLines dòng gần nhất; bản ghi mới nhất ở đầu"
$description.TextAlign = [System.Drawing.ContentAlignment]::MiddleLeft
$description.Dock = [System.Windows.Forms.DockStyle]::Fill

$autoRefresh = New-Object System.Windows.Forms.CheckBox
$autoRefresh.Text = "Tự động cập nhật"
$autoRefresh.Checked = $true
$autoRefresh.AutoSize = $true
$autoRefresh.Dock = [System.Windows.Forms.DockStyle]::Right

$logView = New-Object System.Windows.Forms.RichTextBox
$logView.Dock = [System.Windows.Forms.DockStyle]::Fill
$logView.ReadOnly = $true
$logView.WordWrap = $false
$logView.ScrollBars = [System.Windows.Forms.RichTextBoxScrollBars]::Both
$logView.Font = New-Object System.Drawing.Font("Consolas", 9)

function Update-LogView {
    try {
        $lines = @(Get-Content -LiteralPath $LogPath -Tail $maxLines -Encoding UTF8)
        [array]::Reverse($lines)
        $logView.Lines = $lines
        $logView.SelectionStart = 0
        $logView.SelectionLength = 0
        $logView.ScrollToCaret()
        $updatedAt = Get-Date -Format "HH:mm:ss"
        $description.Text = "Hiển thị $maxLines dòng gần nhất; mới nhất ở đầu — cập nhật lúc $updatedAt"
    } catch {
        $description.Text = "Không thể cập nhật nhật ký: $($_.Exception.Message)"
    }
}

$refreshButton.Add_Click({ Update-LogView })
$refreshTimer = New-Object System.Windows.Forms.Timer
$refreshTimer.Interval = 10000
$refreshTimer.Add_Tick({
    if ($autoRefresh.Checked) {
        Update-LogView
    }
})
$form.Add_FormClosed({
    $refreshTimer.Stop()
    $refreshTimer.Dispose()
})
$refreshTimer.Start()

$toolbar.Controls.Add($description)
$toolbar.Controls.Add($autoRefresh)
$toolbar.Controls.Add($refreshButton)
$form.Controls.Add($logView)
$form.Controls.Add($toolbar)

Update-LogView
[void]$form.ShowDialog()
