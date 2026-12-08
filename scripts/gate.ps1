#!/usr/bin/env pwsh
# Single gate: lint, types, tests, bench. Stops at the first failure.
[CmdletBinding()]
param(
    [string]$Python = "python",
    [switch]$SkipBench
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $steps = @(
        @{ Name = "ruff"; Args = @("-m", "ruff", "check", ".") },
        @{ Name = "mypy"; Args = @("-m", "mypy") },
        @{ Name = "pytest"; Args = @("-m", "pytest", "-q") }
    )
    if (-not $SkipBench) {
        $steps += @{ Name = "bench"; Args = @("-m", "panda_cli.main", "bench") }
    }
    foreach ($step in $steps) {
        Write-Host "[gate] $($step.Name)"
        & $Python @($step.Args)
        if ($LASTEXITCODE -ne 0) {
            throw "[gate] $($step.Name) failed with exit $LASTEXITCODE"
        }
    }
    Write-Host "[gate] all checks passed"
}
finally {
    Pop-Location
}
