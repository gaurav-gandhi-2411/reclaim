# The PowerShell side of scripts/hard_exclusion.py (ADR-0054): dot-source it, then call
# Assert-NotExcluded with every path parameter before the first Get-ChildItem/Resolve-Path.
# Text only: nothing here touches the disk. tests/test_exclusions_fail_closed.py keeps the two
# lists equal to the Python ones.
$ExcludedPrefixes = @('fr-en-', 'intent-router', 'shipdoc')
$ExcludedNames = @('fr-en-', 'intent-router', 'shipdoc')

function Assert-NotExcluded([string[]]$Paths) {
    if (-not ($ExcludedPrefixes | Where-Object { $_ }) -or -not ($ExcludedNames | Where-Object { $_ })) {
        throw 'refusing to start: the hard-exclusion list is empty'
    }
    foreach ($path in @($Paths) + @((Get-Location).Path)) {
        if (-not $path) { continue }
        foreach ($part in ($path -split '[\\/]')) {
            if (-not $part) { continue }
            # The added "-" makes a component that ENDS in `fr-en` count like `fr-en-...`.
            $low = ($part.ToLowerInvariant() -replace '[_\s]', '-') + '-'
            $hit = @($ExcludedPrefixes | Where-Object { $low.StartsWith($_) }) +
                   @($ExcludedNames | Where-Object { $low.Contains($_) })
            # An 8.3 short name (INTENT~1) hides the long name the lists are written in.
            if ($low -match '^(.+?)~\d') {
                $stem = $Matches[1]
                $hit += @($ExcludedNames + $ExcludedPrefixes | Where-Object {
                        $_.StartsWith($stem) -or ($stem -match '^..[0-9a-f]{4}$' -and $_.StartsWith($stem.Substring(0, 2)))
                    })
            }
            if ($hit.Count -gt 0) { throw "refusing to start: '$path' is a protected project" }
        }
    }
}
