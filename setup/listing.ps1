# One-click setup of a listing laptop. Started by the setup file downloaded from the app (Auto Bot, Laptops), which has
# already put the bots in %USERPROFILE%\SellerPilotListingBot\app and given SPH_SERVER, SPH_TOKEN and SPH_ACCOUNT.
# Running it again is safe: it keeps what is already there and carries on.
$account = $env:SPH_ACCOUNT
$title = "$account listing laptop setup"
$steps = 6
. (Join-Path $PSScriptRoot 'common.ps1')

function Add-Shortcuts {
    # Both files are outside the app folder, so an update never changes them while they run.
    $start = Join-Path $root 'start.bat'
    Set-BatchFile $start @"
@echo off
cd /d "%~dp0app\runner"
title Listing bot
echo Keep this window open. It runs the Reverb and Etsy listing jobs you send in the app.
:loop
"..\..\python\python.exe" laptop_update.py
"..\..\python\python.exe" poller.py
if %errorlevel%==75 goto loop
if %errorlevel%==76 (timeout /t 8 >nul & exit /b)
echo.
echo  The bot starts again in 15 seconds. Close this window to stop it.
timeout /t 15 /nobreak >nul
goto loop
"@
    $signIn = Join-Path $root 'sign-in.bat'
    Set-BatchFile $signIn @"
@echo off
cd /d "%~dp0app\runner"
title Listing bot sign in
"..\..\python\python.exe" -u listing_setup.py sign-in
echo.
pause
"@
    $desktop = [Environment]::GetFolderPath('Desktop')
    New-Shortcut $desktop 'Listing bot' $start
    New-Shortcut $desktop 'Listing bot sign in' $signIn
    New-Shortcut ([Environment]::GetFolderPath('Startup')) 'Listing bot' $start
    return $start
}

# Dot-sourced (". listing.ps1"): the functions only.
if ($MyInvocation.InvocationName -eq '.') { return }

try {
    if (-not $env:SPH_ROOT -or -not $env:SPH_TOKEN -or -not $account) {
        throw 'Start setup with the file you downloaded from the app (Auto Bot, Laptops).'
    }
    $root = [System.IO.Path]::GetFullPath($env:SPH_ROOT).TrimEnd('\')
    $runner = Join-Path $root 'app\runner'
    $python = Join-Path $root 'python\python.exe'
    Set-Location -LiteralPath $runner
    Write-Step 1 'Python'
    Install-Python
    Write-Step 2 'Libraries (this can take a few minutes)'
    Install-Libraries
    Write-Step 3 'Chrome'
    Install-Chrome
    Write-Step 4 'Settings'
    & $python listing_setup.py configure | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'The settings could not be saved.' }
    $start = Add-Shortcuts
    Write-Step 5 "Sign in to Reverb and Etsy ($account)"
    [void](Show-Message ("Chrome now opens with two tabs: Reverb and Etsy.`n`n" +
        "Sign in to the $account account in both tabs. Chrome closes by itself when both are signed in.`n`n" +
        "This is the bot's own Chrome, so sign in here even when your normal Chrome is signed in already.`n`n" +
        "$account has only one of the two shops? Sign in to that one, then close this Chrome."))
    # -u: its messages show at once. Python keeps them until the end when they go through a pipe.
    & $python -u listing_setup.py sign-in | Out-Host
    $result = $LASTEXITCODE
    Write-Step 6 'Start the bot'
    Start-Process -FilePath $start -WorkingDirectory $root
    if ($result -eq 0) {
        [void](Show-Message ("The $account laptop is ready.`n`n" +
            "The bot starts by itself with Windows. Keep its window open, and do not let the laptop sleep.`n`n" +
            "Send a small file of 2 or 3 products first and look at them in the shop."))
    } else {
        [void](Show-Message ("The bot is installed and running, but it is not signed in to both shops.`n`n" +
            "The black window says which one is missing. If $account has that shop, double-click " +
            "'Listing bot sign in' on the desktop.") 'OK' 'Warning')
    }
    exit 0
} catch {
    Write-Host ''
    Write-Host "  $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
