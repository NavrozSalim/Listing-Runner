# One-click setup of a listing laptop. Started by the setup file downloaded from the app (Auto Bot, Laptops), which has
# already put the bots in %USERPROFILE%\SellerPilotListingBot\app and given SPH_SERVER, SPH_TOKEN and SPH_ACCOUNT.
# Running it again is safe: it keeps what is already there and carries on. Running the file of another account adds that
# account to this laptop; the ones that are there stay.
# With -SignInOnly (the desktop icon "Listing bot sign in") it only asks the account, the marketplaces, the IP and the
# profile, and opens the shops.
param([switch]$SignInOnly)
$account = $env:SPH_ACCOUNT
$title = "$account listing laptop setup"
$steps = 9
. (Join-Path $PSScriptRoot 'common.ps1')

function Invoke-Setup($command) {
    # Shows what it says, and returns its answer (the line "RESULT <json>") as a list.
    $answer = $null
    & $python -u listing_setup.py $command | ForEach-Object {
        if ("$_".StartsWith('RESULT ')) { $answer = "$_".Substring(7) } else { Write-Host "  $_" }
    }
    if ($LASTEXITCODE -ne 0) { throw 'This step did not work. Send a photo of this window.' }
    # PowerShell 5.1: ConvertFrom-Json gives one array object, so it is unrolled with ForEach-Object.
    if ($answer) { return @(($answer | ConvertFrom-Json) | ForEach-Object { $_ }) }
}

function Select-One($text, $names, $chosen, $button) {
    # The number of the chosen line, or -1 when the window was closed.
    $form = New-Object System.Windows.Forms.Form -Property @{
        Text = $title; ClientSize = '640,400'; StartPosition = 'CenterScreen'; TopMost = $true
        FormBorderStyle = 'FixedDialog'; MaximizeBox = $false; MinimizeBox = $false
        Font = (New-Object System.Drawing.Font 'Segoe UI', 10)
    }
    $label = New-Object System.Windows.Forms.Label -Property @{ Text = $text; Location = '16,12'; Size = '608,64' }
    $list = New-Object System.Windows.Forms.ListBox -Property @{ Location = '16,80'; Size = '608,256'; HorizontalScrollbar = $true }
    foreach ($name in $names) { [void]$list.Items.Add($name) }
    $ok = New-Object System.Windows.Forms.Button -Property @{ Text = $button; Location = '444,352'; Size = '180,32'; Enabled = $false; DialogResult = 'OK' }
    $list.Add_SelectedIndexChanged({ $ok.Enabled = $list.SelectedIndex -ge 0 })
    $form.Controls.AddRange(@($label, $list, $ok))
    if ($chosen -ge 0) { $list.SelectedIndex = $chosen }
    $form.AcceptButton = $ok
    try {
        if ($form.ShowDialog() -ne 'OK') { return -1 }
        return $list.SelectedIndex
    } finally { $form.Dispose() }
}

function Select-Shops($shops) {
    # The marketplaces that are ticked. Nothing when the window was closed.
    $form = New-Object System.Windows.Forms.Form -Property @{
        Text = $title; ClientSize = '520,210'; StartPosition = 'CenterScreen'; TopMost = $true
        FormBorderStyle = 'FixedDialog'; MaximizeBox = $false; MinimizeBox = $false
        Font = (New-Object System.Drawing.Font 'Segoe UI', 10)
    }
    $label = New-Object System.Windows.Forms.Label -Property @{ Location = '16,12'; Size = '488,64'; Text =
        "Which marketplaces can you sign in to for $account now?`nLeave out the one you have no login for yet. The bot asks for it again when it starts." }
    $form.Controls.Add($label)
    $ok = New-Object System.Windows.Forms.Button -Property @{ Text = 'Continue'; Location = '364,162'; Size = '140,32'; DialogResult = 'OK' }
    $boxes = @()
    foreach ($shop in $shops) {
        $box = New-Object System.Windows.Forms.CheckBox -Property @{
            Text = $shop.name; Checked = [bool]$shop.chosen; Location = "20,$(84 + 32 * $boxes.Count)"; Size = '300,28' }
        $boxes += $box
        $form.Controls.Add($box)
    }
    foreach ($box in $boxes) { $box.Add_CheckedChanged({ $ok.Enabled = @($boxes | Where-Object { $_.Checked }).Count -gt 0 }) }
    $form.Controls.Add($ok)
    $form.AcceptButton = $ok
    try {
        if ($form.ShowDialog() -ne 'OK') { return }
        return @($boxes | Where-Object { $_.Checked } | ForEach-Object { $_.Text })
    } finally { $form.Dispose() }
}

function Set-Shops {
    # Which marketplaces this laptop works for. The runner takes no jobs of the other one until a person signed in there.
    $picked = @(Select-Shops @(Invoke-Setup 'shops'))
    if ($picked.Count -eq 0) { throw 'Stopped: no marketplace was chosen.' }
    $env:SPH_SHOPS = $picked -join ','
    Write-Host "  $($picked -join ' and ')"
}

function Get-ChosenIndex($rows) {
    for ($i = 0; $i -lt $rows.Count; $i++) { if ($rows[$i].chosen) { return $i } }
    return -1
}

function Set-Connection {
    # Which IP the shops see: one of the SoftEther connections of this laptop. Asked until the person says it is right.
    while ($true) {
        $found = @(Invoke-Setup 'connections')
        if ($found.Count -eq 0) {
            $answer = Show-Message ("No SoftEther connection was found on this laptop.`n`n" +
                "Yes: use the laptop's own internet for $account.`n" +
                "No: stop here. Add the connection in SoftEther VPN Client first, then start this again.") 'YesNo' 'Warning'
            if ($answer -ne 'Yes') { throw 'Stopped: there is no SoftEther connection on this laptop yet.' }
        }
        $names = @($found | ForEach-Object { "$($_.name)     $($_.server)" + $(if ($_.on) { '     (connected now)' }) + $(if ($_.used) { "     ($($_.used) uses this one)" }) })
        $names += "No VPN: this laptop's own internet"
        $pick = 0
        if ($found.Count) {
            $pick = Select-One ("Which IP should the bot use for ${account}?`n" +
                "These are the SoftEther connections of this laptop. The bot connects it before it opens a shop.") $names (Get-ChosenIndex $found) 'Connect this one'
            if ($pick -lt 0) { throw 'Stopped: no IP was chosen.' }
        }
        $env:SPH_VPN = if ($pick -lt $found.Count) { $found[$pick].name } else { '' }
        $result = @(Invoke-Setup 'connect')[0]
        if (-not $result.ok) {
            [void](Show-Message $result.why 'OK' 'Warning')
            if ($found.Count -eq 0) { throw 'Stopped: this laptop has no internet.' }
            continue
        }
        $through = if ($env:SPH_VPN) { "through $($env:SPH_VPN)" } else { 'on its own internet' }
        $text = "This laptop now has the IP $($result.ip) ($through)."
        if ($result.why) { $text += "`n`nTake care: $($result.why)" }
        if ((Show-Message "$text`n`nIs this the right IP for ${account}?" 'YesNo' 'Question') -eq 'Yes') {
            $env:SPH_IP = $result.ip
            Write-Host "  IP $($result.ip) $through."
            return
        }
        if ($found.Count -eq 0) { throw 'Stopped: the IP was not right.' }
    }
}

function Set-Profile {
    # Which Chrome profile the bot works in. True when a person still has to sign in there.
    $found = @(Invoke-Setup 'profiles')
    $pick = 0       # no older listing bot on this laptop: there is only the bot's own Chrome
    if ($found.Count -gt 1) {
        $pick = Select-One ("Which login profile should the bot use for ${account}?`n" +
            "Your normal Chrome profiles are not in this list, because Chrome does not let a bot work in them. The bot has " +
            'its own Chrome for that.') @($found | ForEach-Object { $_.text }) (Get-ChosenIndex $found) 'Use this profile'
    }
    if ($pick -lt 0) { throw 'Stopped: no login profile was chosen.' }
    $env:SPH_CHROME = $found[$pick].chrome
    $env:SPH_PROFILE = $found[$pick].profile
    Write-Host "  $($found[$pick].text)"
    return (-not $found[$pick].ready)
}

function Start-SignIn($new) {
    # The shops in the chosen profile, on the chosen IP. The code of listing_setup.py sign-in.
    $shops = @("$env:SPH_SHOPS" -split ',')
    $names = $shops -join ' and '
    if ($new) {
        $text = "Chrome does not let a bot work in your normal Chrome profiles. So the bot has its own Chrome for $account. " +
            "Its name is '$account listing bot'.`n`n" +
            "It opens now, new and empty, with $names. Sign in to the $account account there.`n`n" +
            "You do this only once: the bot keeps the sign-in. Chrome closes by itself after that."
    } else {
        $text = "Chrome now opens $names.`n`n" +
            "Signed in to $account already? Then you do nothing, and Chrome closes by itself. If not, sign in there."
    }
    if ($shops.Count -gt 1) { $text += "`n`nCannot sign in to one of them now? Sign in to the other one, then close this Chrome." }
    [void](Show-Message $text)
    # -u: its messages show at once. Python keeps them until the end when they go through a pipe.
    & $python -u listing_setup.py sign-in | Out-Host
    return $LASTEXITCODE
}

function Stop-OldRunner {
    # Two listing bots on one laptop would change the IP under each other while a shop is open.
    while ($true) {
        $old = @(Get-CimInstance Win32_Process | Where-Object {
            $_.Name -like 'python*' -and $_.CommandLine -match 'poller\.py' -and $_.ExecutablePath -ne $python })
        if ($old.Count -eq 0) { return }
        $answer = Show-Message ("Another bot window is open on this laptop (python poller.py). Is it the old Listing Runner?`n`n" +
            "Close that window when it has no job, and do not start it here again: two listing bots would change the IP " +
            "under each other.`n`nOK: I closed it.`nCancel: it is another program, go on.") 'OKCancel' 'Warning'
        if ($answer -ne 'OK') { return }
    }
}

function Get-Accounts {
    # The accounts this laptop is set up for: each has its own settings file. Python may not be here yet.
    $names = foreach ($file in @(Get-ChildItem -LiteralPath $root -Filter 'stores*.json' -File -ErrorAction SilentlyContinue)) {
        try { @((Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json).stores.PSObject.Properties.Name)[0] } catch { }
    }
    return @($names | Where-Object { $_ } | Sort-Object -Unique)
}

function Test-OtherAccount {
    # True when this account may be added: it is here already, it is the first one, or the person says yes.
    $here = @(Get-Accounts)
    if ($here.Count -eq 0 -or $here -contains $account) { return $true }
    $names = $here -join ' and '
    return (Show-Message ("This laptop already runs $names.`n`nAdd $account to it too? $names $(if ($here.Count -gt 1) { 'stay' } else { 'stays' }) as before.`n`n" +
        "The bot does one job at a time and the accounts take turns. Before each job it connects the IP of that account " +
        "and opens that account's own Chrome.") 'YesNo' 'Question') -eq 'Yes'
}

function Set-Account {
    # Listing bot sign in, on a laptop with several accounts: which one?
    $found = @(Invoke-Setup 'accounts')
    if ($found.Count -lt 2) { return }
    $pick = Select-One "Which account do you want to sign in or change?" @($found | ForEach-Object { $_.text }) (Get-ChosenIndex $found) 'Continue'
    if ($pick -lt 0) { throw 'Stopped: no account was chosen.' }
    $script:account = $env:SPH_ACCOUNT = $found[$pick].name
    $script:title = "$($script:account) listing laptop setup"
}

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
set "SPH_ACCOUNT=$account"
set "SPH_ROOT=%~dp0."
powershell -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0app\runner\setup\listing.ps1" -SignInOnly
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
    if (-not $env:SPH_ROOT -or -not $account -or -not ($env:SPH_TOKEN -or $SignInOnly)) {
        throw 'Start setup with the file you downloaded from the app (Auto Bot, Laptops).'
    }
    $root = [System.IO.Path]::GetFullPath($env:SPH_ROOT).TrimEnd('\')
    $runner = Join-Path $root 'app\runner'
    $python = Join-Path $root 'python\python.exe'
    Set-Location -LiteralPath $runner
    if ($SignInOnly) {
        & $python -u listing_setup.py hold | Out-Host
        if ($LASTEXITCODE -eq 5) {
            throw ('The bot is working on a job, so its IP and profile stay as they are. Does it ask you to sign in? Do ' +
                   "that in the bot's Chrome window. If not, start this again when the job is done.")
        }
        Set-Account
        Set-Shops
        Set-Connection
        $new = Set-Profile
        Invoke-Setup 'save'
        $result = Start-SignIn $new
        exit $result
    }
    if (-not (Test-OtherAccount)) { Write-Host '  Nothing was changed.'; exit 0 }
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
    Stop-OldRunner
    Write-Step 5 "Marketplaces of $account"
    Set-Shops
    Write-Step 6 "IP for $account (SoftEther)"
    Set-Connection
    Write-Step 7 "Login profile for $account"
    $new = Set-Profile
    Invoke-Setup 'save'
    Write-Step 8 "Sign in to $($env:SPH_SHOPS -replace ',', ' and ') ($account)"
    $result = Start-SignIn $new
    Write-Step 9 'Start the bot'
    Start-Process -FilePath $start -WorkingDirectory $root
    if ($result -eq 0) {
        $only = if ($env:SPH_SHOPS -notmatch ',') { "It runs only the $($env:SPH_SHOPS) jobs of $account. When you start the bot, it asks if you want to sign in to the other marketplace.`n`n" }
        $here = @(Get-Accounts)
        $ready = if ($here.Count -gt 1) { "This laptop now runs $($here -join ' and ')." } else { "The $account laptop is ready." }
        [void](Show-Message ("$ready`n`n$only" +
            "The bot starts by itself with Windows. Keep its window open, and do not let the laptop sleep.`n`n" +
            "Send a small file of 2 or 3 products first and look at them in the shop."))
    } else {
        [void](Show-Message ("The bot is installed and running, but a sign-in is missing. The black window says which one.`n`n" +
            "The bot asks for it again when it starts. Or double-click 'Listing bot sign in' on the desktop.") 'OK' 'Warning')
    }
    exit 0
} catch {
    Write-Host ''
    Write-Host "  $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    if ($SignInOnly -and $root) { Remove-Item -LiteralPath (Join-Path $root 'signing-in.txt') -ErrorAction SilentlyContinue }
}
