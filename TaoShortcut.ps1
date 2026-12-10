# Tao shortcut "Ghi Am - Text" co icon tren Desktop va Start Menu (ghim duoc len taskbar)
$d = Split-Path -Parent $MyInvocation.MyCommand.Path
$w = New-Object -ComObject WScript.Shell
$places = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))
foreach ($p in $places) {
    $s = $w.CreateShortcut((Join-Path $p 'Ghi Am - Text.lnk'))
    $s.TargetPath = Join-Path $d '.venv\Scripts\pythonw.exe'
    $s.Arguments = '"' + (Join-Path $d 'ghiam2text.py') + '"'
    $s.WorkingDirectory = $d
    $s.IconLocation = (Join-Path $d 'ghiam2text.ico') + ',0'
    $s.Description = 'Chuyen ghi am thanh text'
    $s.Save()
    Write-Output ("Da tao: " + (Join-Path $p 'Ghi Am - Text.lnk'))
}
