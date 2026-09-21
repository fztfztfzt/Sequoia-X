$startup = [Environment]::GetFolderPath('Startup')
$lnk = Join-Path $startup 'Sequoia-X.lnk'
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($lnk)
$s.TargetPath = 'E:\Work\Sequoia-X\run.bat'
$s.WorkingDirectory = 'E:\Work\Sequoia-X'
$s.Description = 'Sequoia-X Web 控制台'
$s.WindowStyle = 7
$s.Save()
Write-Output "Created: $lnk"
