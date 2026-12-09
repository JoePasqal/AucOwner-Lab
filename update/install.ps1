param([ValidateSet('Update','Rollback')][string]$Mode = 'Update')
$ErrorActionPreference = 'Stop'
try {
    Add-Type -AssemblyName System.Windows.Forms
    $picker = New-Object System.Windows.Forms.FolderBrowserDialog
    $picker.Description = 'Выберите папку установленной AucOwner Local Lab (например E:\AucOwner-Lab)'
    $picker.SelectedPath = 'E:\AucOwner-Lab'
    $picker.ShowNewFolderButton = $false
    if ($picker.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit 1 }
    $labRoot = $picker.SelectedPath
    $python = Join-Path $labRoot '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) { $python = Join-Path $labRoot 'runtime\python.exe' }
    if (!(Test-Path -LiteralPath $python)) { throw 'Python установленной программы не найден. Выберите папку AucOwner-Lab.' }
    $arguments = @((Join-Path $PSScriptRoot 'update_gift.py'), '--root', $labRoot)
    if ($Mode -eq 'Rollback') { $arguments += '--rollback' }
    & $python @arguments
    exit $LASTEXITCODE
}
catch {
    Write-Host ('Ошибка: ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
