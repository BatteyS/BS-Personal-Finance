<#
.SYNOPSIS
Personal Finance, set up on Windows in one step. When it finishes, Personal Finance is in the
Start menu and on your Desktop: click it to open the page.

.DESCRIPTION
Paste this line into PowerShell (in the Start menu, type PowerShell) and press Enter:

  irm https://raw.githubusercontent.com/BatteyS/BS-Personal-Finance/main/install.ps1 | iex

It runs in the window you have open and puts back the PowerShell settings it changes: a line that
starts a second PowerShell to run a download can be refused by antivirus ("Access is denied").

In a copy you already have, run it from that folder instead:

  powershell -ExecutionPolicy Bypass -File install.ps1

It installs only what is missing, all of it for you alone, and needs no administrator rights.
It is install.sh's counterpart, step for step. In order:

  1. git: Git for Windows from winget, for this user only, or where winget can't, MinGit (the
     small git for programs) from GitHub into %LOCALAPPDATA%\Programs\MinGit.
  2. uv, which runs the Python this tracker is pinned to.
  3. Your copy, in %USERPROFILE%\personal-finance, and its Python packages. A copy that's
     already there is brought up to date, unless it has changes of yours.
  4. Personal Finance in the Start menu and on your Desktop, which starts the page and opens it
     (launch.pyw, with no console window). The link bs-personal-finance://launch, which the
     Launch button on seanbattey.com uses, does the same.

Run it again whenever you like: what is done is skipped, your copy is brought up to the newest
version, and the shortcuts and the link are made again, which is how to bring them back or point
them at a copy you moved. Everything it runs prints into
%LOCALAPPDATA%\Personal Finance\Personal Finance install.log.

.PARAMETER Dir
Where the copy goes (default %USERPROFILE%\personal-finance). Run from inside a copy, that copy
is used.

.PARAMETER NoOpen
Don't open the page at the end.

.EXAMPLE
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/BatteyS/BS-Personal-Finance/main/install.ps1))) -Dir D:\personal-finance

The one-line install with an option, pasted into PowerShell.
#>
[CmdletBinding()]
param(
    [string]$Dir = '',
    [switch]$NoOpen
)

# This file stays ASCII: Windows PowerShell 5.1 reads a script file with no byte-order mark as the
# PC's own code page.

# All of it runs in a scope of its own, so a window it is pasted into keeps its settings. "script:"
# would mean that window's variables there, so what a function finds goes into $Run.
& {

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Windows PowerShell's progress bar slows downloads to a crawl

$RepoUrl = if ($env:PF_REPO_URL) { $env:PF_REPO_URL } else { 'https://github.com/BatteyS/BS-Personal-Finance.git' }
$ReadmeUrl = 'https://github.com/BatteyS/BS-Personal-Finance#get-started'
$UvVersion = '0.13.6'   # the uv fetched where there is none; install.sh and the Dockerfile name the same
$AppName = 'Personal Finance'
$UrlScheme = 'bs-personal-finance'   # the shortcuts' command also answers bs-personal-finance://launch
$LinkKey = "HKCU:\Software\Classes\$UrlScheme"
$LocalAppData = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path $HOME 'AppData\Local' }
# Windows's own paths are written out, not joined: Join-Path refuses a drive this PC lacks, as a
# test's C:\ on a Mac.
$AppData = "$LocalAppData\$AppName"   # the logs and the icon, as ~/Library/Logs holds the Mac's
$Icon = "$AppData\Personal Finance.ico"
$MinGit = "$LocalAppData\Programs\MinGit"
$Desktop = if ($env:PF_DESKTOP) { $env:PF_DESKTOP } else { [Environment]::GetFolderPath('Desktop') }
$StartMenu = if ($env:PF_START_MENU) { $env:PF_START_MENU } else { [Environment]::GetFolderPath('Programs') }

$Run = @{ Git = $null; Uv = $null; Updated = $false; Log = "$AppData\Personal Finance install.log" }
$StopMarker = 'The Personal Finance install stopped.'   # what Stop-Install throws, once it has said why

# Started for this alone (-File, or -c with the one line), the script's exit is the process's.
# Pasted into a PowerShell window of yours (an editor's is started with -NoExit), it returns
# instead, so the window stays open.
$StartedWith = [Environment]::GetCommandLineArgs()
$OwnProcess = [bool]$PSCommandPath -or
    ([bool]($StartedWith -match '^[-/](c|command|e|ec|encodedcommand|f|file)$') -and -not ($StartedWith -match '^[-/]noe'))

# ------------------------------------------------------------------ output

function Write-Step([string]$Text) { Write-Host ''; Write-Host $Text -ForegroundColor Cyan }
function Write-Ok([string]$Text) { Write-Host '  ' -NoNewline; Write-Host 'ok' -ForegroundColor Green -NoNewline; Write-Host "    $Text" }
function Write-Note([string]$Text) { Write-Host "        $Text" }

function Write-InstallLog([string[]]$Lines) {
    if ($Run.Log -and $Lines) { Add-Content -LiteralPath $Run.Log -Value $Lines -Encoding UTF8 }
}

function Show-LogTail {
    if (-not ($Run.Log -and (Test-Path -LiteralPath $Run.Log))) { return }
    Write-Host ''
    Write-Host "  The end of $($Run.Log):"
    Get-Content -LiteralPath $Run.Log -Tail 15 | ForEach-Object { Write-Host "    $_" }
}

# Stops the install, saying why and what to do. The lines after the first are shown as they are.
function Stop-Install([string[]]$Message) {
    Write-Host ''
    Write-Host 'Stopped: ' -ForegroundColor Red -NoNewline
    Write-Host $Message[0]
    $Message | Select-Object -Skip 1 | ForEach-Object { Write-Host $_ }
    Write-Host ''
    Write-Host 'Running the same command again picks up where this stopped.'
    throw [System.OperationCanceledException]::new($StopMarker)
}

# Runs a program with what it prints going to the log, and says whether it succeeded. Windows
# PowerShell turns a program's stderr into errors, which would stop this script, so they're let be.
function Invoke-Logged([string]$FilePath, [string[]]$ArgumentList = @()) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = 1
    try {
        Write-InstallLog "> $FilePath $($ArgumentList -join ' ')"
        $output = & $FilePath @ArgumentList 2>&1 | ForEach-Object { "$_" }
        Write-InstallLog $output
        return ($LASTEXITCODE -eq 0)
    } catch {
        Write-InstallLog "$_"
        return $false
    } finally {
        $ErrorActionPreference = $saved
    }
}

# What a program prints on stdout, trimmed, whether it succeeds or not. Its stderr goes to the log.
function Get-Said([string]$FilePath, [string[]]$ArgumentList = @()) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = 1
    try {
        $output = & $FilePath @ArgumentList 2>&1 | ForEach-Object {
            if ($_ -is [Management.Automation.ErrorRecord]) { Write-InstallLog "$_" } else { $_ }
        }
        return ((@($output) -join "`n").Trim())
    } catch {
        return ''
    } finally {
        $ErrorActionPreference = $saved
    }
}

# The same, or $null when it fails.
function Get-Output([string]$FilePath, [string[]]$ArgumentList = @()) {
    $said = Get-Said $FilePath $ArgumentList
    if ($LASTEXITCODE -eq 0) { return $said }
    return $null
}

# The first of these files that exists.
function Find-File([string[]]$Candidates) {
    foreach ($candidate in $Candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) { return $candidate }
    }
    return $null
}

function Find-Program([string]$Name) {
    $found = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    return $null
}

# Programs this run installs aren't on its PATH until a new window opens: add their folder now.
function Add-ToPath([string]$Folder) {
    if (($env:Path -split ';') -notcontains $Folder) { $env:Path = "$Folder;$env:Path" }
}

# ------------------------------------------------------------------ checks

function Get-Architecture {
    $machine = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    switch ($machine) { 'ARM64' { 'arm64' } 'x86' { 'x86' } default { 'x64' } }
}

function Invoke-Preflight {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        Stop-Install "This installer is for Windows. On a Mac, use install.sh, the line under On a Mac in Get started: $ReadmeUrl"
    }
    $version = [Environment]::OSVersion.Version
    if ($version.Major -lt 10) {
        Stop-Install "This PC has Windows $version; Personal Finance needs Windows 10 or 11."
    }
    $windows = if ($version.Build -ge 22000) { 'Windows 11' } else { 'Windows 10' }
    $about = "$windows (build $($version.Build)), $(Get-Architecture), PowerShell $($PSVersionTable.PSVersion)"
    try {
        New-Item -ItemType Directory -Force -Path $AppData | Out-Null
        Set-Content -LiteralPath $Run.Log -Value "--- install.ps1, $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $about" -Encoding UTF8
    } catch {
        $Run.Log = $null
    }
    Write-Ok $about
    $principal = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Note "This PowerShell runs as administrator, which isn't needed: everything goes into your own"
        Write-Note "user folders. A plain PowerShell window does the same."
    }
    # Windows PowerShell on an older Windows 10 may not offer TLS 1.2, which GitHub needs.
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
}

# ----------------------------------------------------------------------- git

function Find-Git {
    Find-File @(
        (Find-Program 'git.exe'),
        "$LocalAppData\Programs\Git\cmd\git.exe",   # Git for Windows, for this user (winget --scope user)
        $(if ($env:ProgramFiles) { "$env:ProgramFiles\Git\cmd\git.exe" }),
        $(if (${env:ProgramFiles(x86)}) { "${env:ProgramFiles(x86)}\Git\cmd\git.exe" }),
        "$MinGit\cmd\git.exe"
    )
}

# MinGit, the small git Git for Windows makes for programs to use: a zip, so no installer and no
# administrator. launch.pyw knows where it is.
function Install-MinGit {
    $name = @{ x64 = '64-bit'; arm64 = 'arm64'; x86 = '32-bit' }[(Get-Architecture)]
    try {
        $release = Invoke-RestMethod -UseBasicParsing -Uri 'https://api.github.com/repos/git-for-windows/git/releases/latest'
        $asset = $release.assets | Where-Object { $_.name -match "^MinGit-[\d.]+-$name\.zip$" } | Select-Object -First 1
        if (-not $asset) { Write-InstallLog "No MinGit for $name in $($release.tag_name)."; return }
        $zip = Join-Path ([IO.Path]::GetTempPath()) $asset.name
        Write-InstallLog "Downloading $($asset.browser_download_url)"
        Invoke-WebRequest -UseBasicParsing -Uri $asset.browser_download_url -OutFile $zip
        # Unpacked beside its folder, then renamed: Find-Git takes a git.exe in there for a whole git.
        $new = "$MinGit.new"
        foreach ($old in @($MinGit, $new)) {
            if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Recurse -Force }
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $new)
        Move-Item -LiteralPath $new -Destination $MinGit
        Remove-Item -LiteralPath $zip -Force
        Write-InstallLog "MinGit $($release.tag_name) is in $MinGit"
    } catch {
        Write-InstallLog "MinGit didn't install: $_"
    }
}

function Install-Git {
    Write-Step '1. git'
    $Run.Git = Find-Git
    if (-not $Run.Git) {
        $winget = Find-Program 'winget.exe'
        if ($winget) {
            Write-Note 'Installing Git for Windows with winget, for you alone (a minute or two)...'
            $null = Invoke-Logged $winget @('install', '--id', 'Git.Git', '--exact', '--source', 'winget',
                '--scope', 'user', '--silent', '--accept-package-agreements', '--accept-source-agreements',
                '--disable-interactivity')
            $Run.Git = Find-Git
        }
        if (-not $Run.Git) {
            Write-Note 'Downloading MinGit, the small git for programs, from GitHub...'
            Install-MinGit
            $Run.Git = Find-Git
        }
        if (-not $Run.Git) {
            Show-LogTail
            Stop-Install "git didn't install: see above. Install Git for Windows from https://git-scm.com/download/win, then run this again."
        }
    }
    Add-ToPath (Split-Path -Parent $Run.Git)
    Write-Ok "$(Get-Output $Run.Git @('--version')) at $($Run.Git)"
}

# ---------------------------------------------------------------------- uv

function Find-Uv {
    Find-File @(
        (Find-Program 'uv.exe'),
        "$HOME\.local\bin\uv.exe",   # where Astral's installer puts it
        $(if ($env:XDG_BIN_HOME) { "$env:XDG_BIN_HOME\uv.exe" }),
        "$HOME\.cargo\bin\uv.exe"
    )
}

# Runs a maker's own installer in this program, in a runspace of its own, so its exit and its settings
# stay out of this script, and no second PowerShell is started, which antivirus can refuse. It unpacks
# with Expand-Archive, which Windows's default policy won't load: hence Bypass, for this process alone.
function Invoke-Installer([string]$Url) {
    Write-InstallLog "> irm $Url | iex"
    $policy = $env:PSExecutionPolicyPreference
    $env:PSExecutionPolicyPreference = 'Bypass'
    $shell = [PowerShell]::Create()
    try {
        $said = @($shell.AddScript((Get-Installer $Url)).Invoke())
        Write-InstallLog @(@($said) + @($shell.Streams.Information) + @($shell.Streams.Warning) + @($shell.Streams.Error) | ForEach-Object { "$_" })
    } catch {
        Write-InstallLog "$_"
    } finally {
        $shell.Dispose()
        $env:PSExecutionPolicyPreference = $policy
    }
}

# An installer's text, which some servers send as bytes.
function Get-Installer([string]$Url) {
    $text = Invoke-RestMethod -Uri $Url -UseBasicParsing
    if ($text -is [byte[]]) { return [Text.Encoding]::UTF8.GetString($text) }
    return "$text"
}

function Install-Uv {
    Write-Step '2. uv, which runs Python'
    $Run.Uv = Find-Uv
    if (-not $Run.Uv) {
        Write-Note "Installing uv $UvVersion from astral.sh..."
        Invoke-Installer "https://astral.sh/uv/$UvVersion/install.ps1"
        $Run.Uv = Find-Uv
        if (-not $Run.Uv) { Show-LogTail; Stop-Install "uv didn't install: see above." }
    }
    Add-ToPath (Split-Path -Parent $Run.Uv)
    Write-Ok "$(Get-Output $Run.Uv @('--version')) at $($Run.Uv)"
}

# ---------------------------------------------------------------- the copy

# A copy of this tracker: a folder with the dashboard and the launchers in it.
function Test-Copy([string]$Folder) {
    (Test-Path -LiteralPath (Join-Path $Folder 'dashboard.py')) -and (Test-Path -LiteralPath (Join-Path $Folder 'launch.sh'))
}

# Bring a copy that's already there up to date with updates.py, which never writes over anything of
# yours. The newest one, from the repository: the copy's own may be from before December 2026, when
# the repository's history was replaced, and couldn't follow it. It comes out of git in a zip, since
# Windows PowerShell would write what git prints in an encoding of its own.
function Update-Copy {
    if (-not (Test-Path -LiteralPath (Join-Path $Dir '.git'))) { return }
    $before = Get-Output $Run.Git @('-C', $Dir, 'rev-parse', 'HEAD')
    $said = $null
    $newest = Join-Path ([IO.Path]::GetTempPath()) "personal-finance-update-$PID"
    try {
        if (Test-Path -LiteralPath $newest) { Remove-Item -LiteralPath $newest -Recurse -Force }
        $null = New-Item -ItemType Directory -Path $newest
        if ((Invoke-Logged $Run.Git @('-C', $Dir, 'fetch', '--quiet', 'origin', 'main')) -and
            (Invoke-Logged $Run.Git @('-C', $Dir, 'archive', '--format=zip', '-o', "$newest.zip", 'origin/main', 'updates.py'))) {
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [IO.Compression.ZipFile]::ExtractToDirectory("$newest.zip", $newest)
            $said = Get-Said $Run.Uv @('--directory', $Dir, 'run', '--quiet', '--no-project', (Join-Path $newest 'updates.py'), 'update', $Dir)
        }
    } catch {
        Write-InstallLog "$_"
    } finally {
        Remove-Item -LiteralPath $newest, "$newest.zip" -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (-not $said) {
        Write-Note "It couldn't be brought up to date just now (see $($Run.Log)); it works as it is."
        return
    }
    Write-InstallLog $said
    if ((Get-Output $Run.Git @('-C', $Dir, 'rev-parse', 'HEAD')) -ne $before) { $Run.Updated = $true }
    if ($said -match '^(Updated|Already)') {
        Write-Ok ($said -replace ' Restart the page.*$', '')   # Restart-Page sees to that
    } else {
        Write-Note $said
    }
}

# A page started before the update still runs the old code: stop it, and the next start is new.
# Before uv sync, since Windows won't replace a package's DLL that a running page has loaded.
function Restart-Page {
    if (-not $Run.Updated) { return }
    $python = Join-Path $Dir '.venv\Scripts\python.exe'
    $launcher = Join-Path $Dir 'launch.pyw'
    if ((Test-Path -LiteralPath $python) -and (Test-Path -LiteralPath $launcher)) {
        $null = Invoke-Logged $python @($launcher, '--stop')
    }
}

# Whether a folder is inside OneDrive, or in Documents or on the Desktop, which OneDrive often keeps.
function Test-Synced([string]$Folder) {
    $roots = @($env:OneDrive, $env:OneDriveConsumer, $env:OneDriveCommercial,
        [Environment]::GetFolderPath('MyDocuments'), [Environment]::GetFolderPath('Desktop')) | Where-Object { $_ }
    foreach ($root in $roots) {
        if ($Folder.StartsWith($root.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Install-Copy {
    Write-Step '3. Your copy'
    if ((Test-Path -LiteralPath $Dir) -and -not (Test-Copy $Dir)) {
        Stop-Install @("$Dir is already there and isn't a copy of Personal Finance. Move it, or name another folder with -Dir:",
            '', "  & ([scriptblock]::Create((irm https://raw.githubusercontent.com/BatteyS/BS-Personal-Finance/main/install.ps1))) -Dir $HOME\some-other-folder")
    }
    if (-not (Test-Path -LiteralPath $Dir)) {
        if (-not (Invoke-Logged $Run.Git @('clone', '--quiet', $RepoUrl, $Dir))) {
            Show-LogTail
            Stop-Install "Couldn't download Personal Finance from $($RepoUrl): see above."
        }
        Write-Ok "made $Dir"
    } else {
        Write-Ok $Dir
        Update-Copy
        Restart-Page
    }
    if (Test-Synced $Dir) {
        Write-Note 'This folder may be kept in OneDrive, which can move files to the cloud and'
        Write-Note "break the Python packages. A folder that isn't synced, like $HOME\personal-finance, is safer."
    }
    Write-Note 'Installing Python and the packages (a minute or two the first time)...'
    if (-not (Invoke-Logged $Run.Uv @('--directory', $Dir, 'sync'))) {
        Show-LogTail
        Stop-Install "The packages didn't install: see above."
    }
    Write-Ok 'packages installed'
    New-Item -ItemType Directory -Force -Path (Join-Path $Dir 'data') | Out-Null
}

# ------------------------------------------------- the shortcuts and the link

# What the shortcuts and the link run: launch.pyw under the copy's pythonw.exe, the Python that
# opens no console window.
function Get-Launcher([string]$Folder) {
    [pscustomobject]@{
        Program   = "$Folder\.venv\Scripts\pythonw.exe"
        Arguments = '"' + "$Folder\launch.pyw" + '"'
        Folder    = $Folder
    }
}

# The command line the link runs: the shortcut's, as one string. What follows the scheme in the
# link is never passed on, as on the Mac.
function Get-LinkCommand($Launcher) {
    '"{0}" {1}' -f $Launcher.Program, $Launcher.Arguments
}

# Whether the shortcut at $Path is a Personal Finance this installer made.
function Test-OurShortcut([string]$Path) {
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
    ($shortcut.TargetPath -like '*\pythonw.exe') -and ($shortcut.Arguments -like '*launch.pyw*')
}

function New-Shortcut([string]$Path, $Launcher) {
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force }
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
    $shortcut.TargetPath = $Launcher.Program
    $shortcut.Arguments = $Launcher.Arguments
    $shortcut.WorkingDirectory = $Launcher.Folder
    $shortcut.Description = 'Opens Personal Finance in your browser'
    if (Test-Path -LiteralPath $Icon) { $shortcut.IconLocation = "$Icon,0" }
    $shortcut.Save()
}

# bs-personal-finance://launch, for this user: the scheme's key under HKCU\Software\Classes, made
# anew each time, with the command the shortcuts run.
function Register-Link($Launcher) {
    if (Test-Path -LiteralPath $LinkKey) { Remove-Item -LiteralPath $LinkKey -Recurse -Force }
    # The command's key first, which makes the scheme's key and shell\open on the way. New-Item
    # -Force on a key that's already there would empty it.
    $null = New-Item -Path "$LinkKey\shell\open\command" -Value (Get-LinkCommand $Launcher) -Force
    Set-ItemProperty -LiteralPath $LinkKey -Name '(default)' -Value "URL:$AppName"
    $null = New-ItemProperty -LiteralPath $LinkKey -Name 'URL Protocol' -Value '' -PropertyType String -Force
    # The name a browser shows when it asks whether to open the link, in place of Python's.
    $null = New-ItemProperty -LiteralPath "$LinkKey\shell\open" -Name 'FriendlyAppName' -Value $AppName -PropertyType String -Force
    if (Test-Path -LiteralPath $Icon) { $null = New-Item -Path "$LinkKey\DefaultIcon" -Value "$Icon,0" -Force }
}

function Install-Shortcuts {
    Write-Step '4. Personal Finance in the Start menu and on your Desktop'
    if (-not (Test-Path -LiteralPath (Join-Path $Dir 'launch.pyw'))) {
        Stop-Install "$Dir has no launch.pyw, which opens the page on Windows: it is older than that. Bring it up to date (in it: git pull), then run this again."
    }
    $launcher = Get-Launcher $Dir
    if (-not (Test-Path -LiteralPath $launcher.Program)) {
        Show-LogTail
        Stop-Install "$($launcher.Program) isn't there, so the packages didn't install as they should: see above."
    }
    $links = @((Join-Path $StartMenu "$AppName.lnk"), (Join-Path $Desktop "$AppName.lnk"))
    foreach ($link in $links) {
        if ((Test-Path -LiteralPath $link) -and -not (Test-OurShortcut $link)) {
            Stop-Install "$(Split-Path -Parent $link) already has something else called $AppName, which stays as it is. Rename it, then run this again."
        }
    }
    # The app's own icon (icon.py), in place of Python's.
    if (-not (Invoke-Logged $Run.Uv @('--directory', $Dir, 'run', '--quiet', 'icon.py', '--ico', $Icon))) {
        Write-Note "The icon couldn't be drawn (see $($Run.Log)), so the shortcuts show Python's."
    }
    try {
        foreach ($link in $links) {
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $link) | Out-Null
            New-Shortcut $link $launcher
            Write-Ok $link
        }
        Register-Link $launcher
        Write-Ok "the link $($UrlScheme)://launch"
    } catch {
        Write-InstallLog "$_"
        Stop-Install "Couldn't make Personal Finance's shortcuts: $_"
    }
}

# --------------------------------------------------------------------- run

# Run from inside a copy (-File install.ps1), that copy is used.
$here = if ($PSCommandPath) { Split-Path -Parent $PSCommandPath } else { $null }
if (-not $Dir -and $here -and (Test-Copy $here)) { $Dir = $here }
if (-not $Dir) { $Dir = Join-Path $HOME 'personal-finance' }
$Dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Dir)

$failed = $false
$prompt = $env:GIT_TERMINAL_PROMPT
$env:GIT_TERMINAL_PROMPT = '0'   # never stop to ask for a sign-in
try {
    Write-Step 'Personal Finance'
    Invoke-Preflight
    Install-Git
    Install-Uv
    Install-Copy
    Install-Shortcuts

    Write-Step 'Done'
    Write-Note 'Click Personal Finance in the Start menu or on your Desktop whenever you want the page.'
    Write-Note 'It opens in your browser, with no window of its own, and stops by itself twenty minutes'
    Write-Note 'after its last tab closes.'
    if (-not ((Test-Path -LiteralPath (Join-Path $Dir 'data\accounts.toml')) -and (Test-Path -LiteralPath (Join-Path $Dir 'data\budget.toml')))) {
        Write-Note 'Until you set it up, it shows example accounts and an example budget: see Set it up in'
        Write-Note "$Dir\README.md."
    }
    if (-not $NoOpen) {
        Write-Note 'Opening the page...'
        $ErrorActionPreference = 'Continue'   # what the launcher says on stderr is for the reader
        $global:LASTEXITCODE = 1
        & (Join-Path $Dir '.venv\Scripts\python.exe') (Join-Path $Dir 'launch.pyw')
        $opened = $LASTEXITCODE -eq 0
        $ErrorActionPreference = 'Stop'
        if (-not $opened) { Stop-Install "The page didn't open: see the message above." }
    }
} catch {
    $failed = $true
    if ($_.Exception.Message -ne $StopMarker) {
        # Something this script didn't foresee: say what, and where the rest is.
        Write-InstallLog @("$_", $_.ScriptStackTrace)
        try { Stop-Install @("$_", "What it ran is in $($Run.Log).") } catch { }
    }
} finally {
    $env:GIT_TERMINAL_PROMPT = $prompt
}
if ($failed -and $OwnProcess) { exit 1 }

}
