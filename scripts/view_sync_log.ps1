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
    } catch {
        [System.Windows.Forms.MessageBox]::Show(
            "Không thể đọc nhật ký:`n$($_.Exception.Message)",
            "SDP Sync",
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Error
        ) | Out-Null
    }
}

$refreshButton.Add_Click({ Update-LogView })
$toolbar.Controls.Add($description)
$toolbar.Controls.Add($refreshButton)
$form.Controls.Add($logView)
$form.Controls.Add($toolbar)

Update-LogView
[void]$form.ShowDialog()
