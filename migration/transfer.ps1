param(
    [ValidateSet('export','import','keys')][string]$Action = 'export'
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$bundleRoot = Split-Path -Parent $PSScriptRoot

function Pick-LabFolder([string]$description) {
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    $dialog.Description = $description
    if (Test-Path -LiteralPath 'E:\AucOwner-Lab') { $dialog.SelectedPath = 'E:\AucOwner-Lab' }
    try {
        if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { return $null }
        return $dialog.SelectedPath
    }
    finally { $dialog.Dispose() }
}

function Find-LabPython([string]$selectedRoot) {
    $pythonCandidates = @(
        (Join-Path $selectedRoot '.venv\Scripts\python.exe'),
        (Join-Path $selectedRoot 'runtime\python.exe'),
        'E:\AucOwner-Lab\.venv\Scripts\python.exe',
        'E:\AucOwner-Lab\runtime\python.exe'
    )
    foreach ($pythonCandidate in $pythonCandidates) {
        if (Test-Path -LiteralPath $pythonCandidate) { return $pythonCandidate }
    }
    $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pythonCommand) { return $pythonCommand.Source }
    $previousRoot = Pick-LabFolder 'Python не найден в новой папке. Выберите ПРЕЖНЮЮ установку AucOwner, где Python уже есть.'
    if ($previousRoot) {
        foreach ($relativePython in @('.venv\Scripts\python.exe', 'runtime\python.exe')) {
            $previousPython = Join-Path $previousRoot $relativePython
            if (Test-Path -LiteralPath $previousPython) { return $previousPython }
        }
    }
    throw 'Python не найден. Используйте Python 3.10+ из текущей установки программы.'
}

try {
    $folderNote = if ($Action -eq 'export') {'Выберите ТЕКУЩУЮ папку AucOwner (внутри находится app). Программа должна быть завершена.'} elseif ($Action -eq 'keys') {'Выберите установку AucOwner для защищённого сохранения ключей. Сначала завершите программу.'} else {'Выберите НОВУЮ чистую папку установки. Существующая база не будет перезаписана.'}
    $selectedRoot = Pick-LabFolder $folderNote
    if (!$selectedRoot) { Write-Host 'Действие отменено.'; exit 0 }
    $labPython = Find-LabPython $selectedRoot
    $env:PYTHONIOENCODING = 'utf-8'
    if ($Action -eq 'keys') {
        & $labPython (Join-Path $PSScriptRoot 'install_private_keys.py') --root $selectedRoot
    }
    else {
        if ($Action -eq 'export') {
            $archiveDialog = New-Object System.Windows.Forms.SaveFileDialog
            $archiveDialog.Title = 'Куда сохранить данные и логи AucOwner'
            $archiveDialog.FileName = 'AucOwner-Data-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.zip'
            $archiveDialog.Filter = 'ZIP archive (*.zip)|*.zip'
            $archiveDialog.OverwritePrompt = $true
        }
        else {
            $archiveDialog = New-Object System.Windows.Forms.OpenFileDialog
            $archiveDialog.Title = 'Выберите архив, созданный EXPORT_CURRENT_DATA.cmd'
            $archiveDialog.Filter = 'ZIP archive (*.zip)|*.zip'
        }
        try {
            if ($archiveDialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { Write-Host 'Действие отменено.'; exit 0 }
            $archivePath = $archiveDialog.FileName
        }
        finally { $archiveDialog.Dispose() }
        & $labPython (Join-Path $PSScriptRoot 'transfer_data.py') $Action --root $selectedRoot --archive $archivePath
    }
    if ($LASTEXITCODE -ne 0) { throw 'Действие не завершено. Причина указана выше. Существующие данные не заменяйте вручную.' }
    Write-Host 'Готово.' -ForegroundColor Green
    exit 0
}
catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
