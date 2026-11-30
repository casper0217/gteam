param([int]$Port = 8000)

Set-Location -LiteralPath $PSScriptRoot
& '.\.venv\Scripts\python.exe' -m uvicorn dongguk_guide.app:app --host 127.0.0.1 --port $Port --env-file .env
exit $LASTEXITCODE
