# Helpers of the one-click setup (listing.ps1), which sets $title and $steps first. Needs no administrator, Python or Git.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Add-Type -AssemblyName System.Windows.Forms, System.Drawing, System.IO.Compression.FileSystem

# The official Python package (nuget.org), checked against this fingerprint.
$pythonUrl = 'https://api.nuget.org/v3-flatcontainer/python/3.13.17/python.3.13.17.nupkg'
$pythonHash = 'DCE409744B088F94C6E37BA41F8100C384C27E029E843237364C602D30D475E5'
$chromeUrl = 'https://dl.google.com/chrome/install/latest/chrome_installer.exe'

function Write-Step($number, $text) { Write-Host ''; Write-Host " [$number of $steps] $text" -ForegroundColor Cyan }

function Show-Message($text, $buttons = 'OK', $icon = 'Information') {
    $owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true }
    try { return [System.Windows.Forms.MessageBox]::Show($owner, $text, $title, $buttons, $icon) } finally { $owner.Dispose() }
}

function Find-Chrome {
    $places = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
                "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
                "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe")
    return $places | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}

function Install-Python {
    if (Test-Path -LiteralPath $python) { Write-Host '  Already there.'; return }
    $zip = Join-Path $root 'python.zip'
    Invoke-WebRequest -UseBasicParsing -Uri $pythonUrl -OutFile $zip
    if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $pythonHash) {
        Remove-Item -LiteralPath $zip
        throw 'The Python download is damaged. Run the setup file again.'
    }
    $new = Join-Path $root 'python-new'
    if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Recurse -Force }
    [System.IO.Compression.ZipFile]::ExtractToDirectory($zip, $new)
    Move-Item -LiteralPath (Join-Path $new 'tools') -Destination (Join-Path $root 'python')
    Remove-Item -LiteralPath $new -Recurse -Force
    Remove-Item -LiteralPath $zip
}

function Install-Libraries {
    & $python -m pip install --disable-pip-version-check --no-warn-script-location -q -r (Join-Path $runner 'requirements-laptop.txt') | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'The libraries could not be installed. Check the internet connection.' }
    & $python -c 'import openpyxl, requests, selenium.webdriver'
    if ($LASTEXITCODE -ne 0) { throw 'The libraries do not start on this laptop. Send a photo of this window.' }
}

function Install-Chrome {
    if (Find-Chrome) { Write-Host '  Already there.'; return }
    $file = Join-Path $root 'chrome_installer.exe'
    Invoke-WebRequest -UseBasicParsing -Uri $chromeUrl -OutFile $file
    $signature = Get-AuthenticodeSignature -FilePath $file
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notlike '*O=Google LLC*') {
        Remove-Item -LiteralPath $file
        throw 'The Chrome installer is not signed by Google, so it was not started.'
    }
    Start-Process -FilePath $file -ArgumentList '/silent', '/install' -Wait
    for ($i = 0; $i -lt 60 -and -not (Find-Chrome); $i++) { Start-Sleep -Seconds 5 }
    Remove-Item -LiteralPath $file -ErrorAction SilentlyContinue
    if (-not (Find-Chrome)) { throw 'Chrome could not be installed. Install Chrome yourself, then run the setup file again.' }
}

function Set-BatchFile($path, $text) {
    # Windows can miss a label (goto loop) in a batch file without Windows line endings, whatever this script has.
    $lines = $text.Replace("`r`n", "`n").Replace("`n", "`r`n") + "`r`n"
    [System.IO.File]::WriteAllText($path, $lines, [System.Text.Encoding]::ASCII)
}

function New-Shortcut($folder, $name, $target) {
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $folder "$name.lnk"))
    $link.TargetPath = $target
    $link.WorkingDirectory = $root
    $link.Save()
}
