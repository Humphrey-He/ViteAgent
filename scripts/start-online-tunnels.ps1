param(
    [string]$SshKey = 'D:\awsomeProject\resources\hsh.pem',
    [string]$RemoteHost = '101.43.127.178',
    [string]$RemoteUser = 'ubuntu'
)

$ssh = 'C:\Windows\System32\OpenSSH\ssh.exe'
if (-not (Test-Path -LiteralPath $ssh)) {
    throw "OpenSSH client not found at $ssh"
}
if (-not (Test-Path -LiteralPath $SshKey)) {
    throw "SSH key not found at $SshKey. Pass the key path with -SshKey."
}

$occupied = @(15433, 16379) | ForEach-Object {
    Get-NetTCPConnection -State Listen -LocalPort $_ -ErrorAction SilentlyContinue
}
if ($occupied) {
    $ports = ($occupied | Select-Object -ExpandProperty LocalPort -Unique) -join ', '
    throw "Local tunnel port(s) already in use: $ports"
}

& $ssh -i $SshKey -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -N `
    -L '127.0.0.1:15433:127.0.0.1:5433' `
    -L '127.0.0.1:16379:127.0.0.1:6379' `
    "$RemoteUser@$RemoteHost"
