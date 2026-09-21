Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ForEach-Object {
    "{0} | {1} | {2}" -f $_.ProcessId, $_.CreationDate, $_.CommandLine
}
