# Retry helpers for the build's `uv sync` step, dot-sourced by build_installer.ps1 (and by
# tests/test_build_uv_sync_retry.py, which drives them with fake output and never runs uv).
#
# Builds 15 and 16 each died within ~5s of `uv sync` with
#   error: Failed to update Windows PE resources: ...\uv-trampoline-NNNN.exe
#     Caused by: The system cannot open the device or file specified. (os error -2147024786)
# -2147024786 is 0x8007006E (ERROR_OPEN_FAILED). Believed to be a third party (Defender) briefly
# holding a just-written exe; an immediate relaunch passed both times. ONLY this error is retried:
# any other uv failure must still fail at once, as before.
#
# The error can hit while uv is still creating the environment. What is left then has a python.exe
# but no pyvenv.cfg, and such a python.exe IS uv's shared Python: build 20's second attempt (29 Dec
# 2026) installed all 77 packages there. So every retry starts from a removed environment, and no
# attempt starts at all while such a leftover is there.

function Test-TransientUvPeError {
    # True when uv's captured output shows the transient PE-resource failure.
    param([AllowNull()][AllowEmptyString()][string[]]$OutputLines)
    $text = ($OutputLines -join "`n")
    return ($text -match 'Failed to update Windows PE resources') -or
        ($text -match 'uv-trampoline[^\r\n]*\.exe') -or
        ($text -match '-2147024786')
}

function Invoke-UvSyncWithRetry {
    # $Invoke must return an object with .ExitCode and .Output (string[]). Up to $MaxAttempts
    # attempts in total; sleeps $DelaySeconds[i] before attempt i+2 (default 5s then 15s).
    param(
        [Parameter(Mandatory)][scriptblock]$Invoke,
        [Parameter(Mandatory)][string]$EnvironmentPath,
        [Parameter(Mandatory)][scriptblock]$RemoveEnvironment,
        [int]$MaxAttempts = 3,
        [int[]]$DelaySeconds = @(5, 15),
        [scriptblock]$Sleep = { param($s) Start-Sleep -Seconds $s }
    )
    for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
        if (Test-Path -LiteralPath $EnvironmentPath) { Assert-OwnEnvironment -Path $EnvironmentPath }
        $result = & $Invoke
        if ($result.ExitCode -eq 0) { return $result }
        if ($attempt -eq $MaxAttempts -or -not (Test-TransientUvPeError -OutputLines $result.Output)) {
            return $result
        }
        $delay = $DelaySeconds[[math]::Min($attempt - 1, $DelaySeconds.Count - 1)]
        Write-Host ("    uv sync attempt $($attempt + 1)/$MaxAttempts after transient PE-resource " +
            "error (exit $($result.ExitCode)); retrying in ${delay}s...")
        & $Sleep $delay
        & $RemoveEnvironment | Out-Host # its progress lines are not part of the result
    }
}

function Assert-OwnEnvironment {
    # Nothing may be installed through an environment that is really the shared Python.
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath (Join-Path $Path "pyvenv.cfg") -PathType Leaf)) {
        throw "$Path has no pyvenv.cfg: its python.exe is uv's shared Python, not an environment"
    }
}

function Invoke-NativeCommand {
    # Runs a program, echoes its output unchanged and returns it with the exit code. stderr is
    # merged under 'Continue' so PS 5.1 does not turn a stderr line into a terminating error.
    param([Parameter(Mandatory)][scriptblock]$Command)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $lines = @(& $Command 2>&1 | ForEach-Object { "$_" })
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $prevEap }
    $lines | ForEach-Object { Write-Host $_ }
    [pscustomobject]@{ ExitCode = $code; Output = $lines }
}

function Assert-InstallTarget {
    # Fails the build unless an install would land in $Path, by two independent answers: that of
    # the environment's own python.exe, and uv's (a dry run: it installs nothing, and --refresh
    # also corrects what uv remembers about this path). No readable answer is a failure too.
    param(
        [Parameter(Mandatory)][string]$Path,
        [scriptblock]$AskPython = { param($exe) & $exe -I -c "import sys; print(sys.prefix)" },
        [scriptblock]$AskUv = { param($exe) uv pip install --dry-run --refresh --python $exe pip }
    )
    Assert-OwnEnvironment -Path $Path
    $exe = Join-Path (Join-Path $Path "Scripts") "python.exe"
    $python = Invoke-NativeCommand { & $AskPython $exe }
    $uv = Invoke-NativeCommand { & $AskUv $exe }
    $answers = [ordered]@{
        "its python.exe" = @($python.Output)[-1]
        "uv" = @($uv.Output | Where-Object { $_ -match ' environment at: ' } |
            ForEach-Object { ($_ -split ' environment at: ', 2)[1] })[0]
    }
    $want = [IO.Path]::GetFullPath($Path).TrimEnd('\', '/')
    foreach ($who in $answers.Keys) {
        $got = "$($answers[$who])".Trim()
        # uv shortens a path below the current folder. What is no path at all stays as it is: refused.
        try {
            if ($got) { $got = [IO.Path]::GetFullPath([IO.Path]::Combine((Get-Location).ProviderPath, $got)) }
        } catch { }
        if ($got.TrimEnd('\', '/') -ne $want) {
            throw "packages would not go into the build environment $want; $who says '$got'"
        }
    }
}
