[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$runtimeRoot = $projectRoot

Push-Location -LiteralPath $projectRoot
try {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw 'uv is required. Install it with: winget install --id=astral-sh.uv -e'
    }

    if (-not (Test-Path -LiteralPath (Join-Path $projectRoot 'src/dongguk_guide/app.py') -PathType Leaf)) {
        # A feature branch can have the launcher before it has the FastAPI source.
        $mainCommit = git rev-parse --verify --quiet 'origin/main^{commit}'
        if ($LASTEXITCODE -ne 0) {
            throw 'FastAPI source is missing. Fetch origin/main before running this branch.'
        }
        $runtimeRoot = Join-Path $projectRoot ".local-run/$mainCommit"
        $runtimeApp = Join-Path $runtimeRoot 'src/dongguk_guide/app.py'
        $runtimePage = Join-Path $runtimeRoot 'src/dongguk_guide/search.html'
        if (-not ((Test-Path -LiteralPath $runtimeApp) -and (Test-Path -LiteralPath $runtimePage))) {
            New-Item -ItemType Directory -Path $runtimeRoot -Force | Out-Null
            $archive = Join-Path $runtimeRoot 'source.zip'
            git archive --format=zip "--output=$archive" $mainCommit
            if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the FastAPI source from origin/main.' }
            Expand-Archive -LiteralPath $archive -DestinationPath $runtimeRoot -Force
        }
        if (-not (Test-Path -LiteralPath $runtimeApp -PathType Leaf)) {
            throw "FastAPI entry point is missing in origin/main ($mainCommit)."
        }
        $runtimePackage = Split-Path -Parent $runtimeApp
        foreach ($file in @('search.html', 'local_app.py', 'route-mascot.png')) {
            $localFile = Join-Path $projectRoot "src/dongguk_guide/$file"
            if (Test-Path -LiteralPath $localFile -PathType Leaf) {
                Copy-Item -LiteralPath $localFile -Destination (Join-Path $runtimePackage $file)
            }
        }
        Write-Host "Running origin/main ($($mainCommit.Substring(0, 7)))."
    }

    $serverArgs = @(
        '-m', 'uvicorn', 'dongguk_guide.local_app:app',
        '--app-dir', (Join-Path $runtimeRoot 'src'),
        '--host', '127.0.0.1',
        '--port', $Port.ToString()
    )
    $envFile = Join-Path $projectRoot '.env'
    if (Test-Path -LiteralPath $envFile -PathType Leaf) {
        $serverArgs += @('--env-file', $envFile)
    }
    uv --cache-dir (Join-Path $projectRoot '.uv-cache') run --locked --extra dev python @serverArgs
    $serverExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

exit $serverExitCode
