# Run the stage-4 agent (MCP + Skill + RAG). ASCII-only on purpose:
# Windows PowerShell 5.1 reads .ps1 as ANSI unless it has a BOM.
# Usage:
#   .\run_stage4.ps1                              # default question
#   .\run_stage4.ps1 "your question here"         # custom question

param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Question
)

$ErrorActionPreference = 'Stop'
$env:HTTP_PROXY = ''
$env:HTTPS_PROXY = ''
$env:ALL_PROXY = ''

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = 'D:\Documents\qwen-agent\6cb4bbgkub\default\agentscope-2.0.8\.venv\Scripts\python.exe'
$keyFile = Join-Path $here 'api_key.txt'

if (-not (Test-Path -LiteralPath $python)) {
    Write-Host "[ERROR] Python env not found: $python" -ForegroundColor Red
    exit 1
}

if (Test-Path -LiteralPath $keyFile) {
    $line = Get-Content -LiteralPath $keyFile -TotalCount 1
    if ($line) { $line = $line.Trim() }
    if ($line -and $line -match '^sk-') {
        $env:DEEPSEEK_API_KEY = $line
        Write-Host "[OK] API key loaded from api_key.txt ($($line.Substring(0,6))...)" -ForegroundColor DarkGray
    } else {
        Write-Host "[ERROR] First line of api_key.txt is not a valid key (should start with sk-)" -ForegroundColor Yellow
        exit 1
    }
} elseif (-not $env:DEEPSEEK_API_KEY) {
    Write-Host "[ERROR] No API key found." -ForegroundColor Yellow
    Write-Host "Create api_key.txt in this folder and paste your key (starts with sk-) on the first line." -ForegroundColor Yellow
    exit 1
}

Push-Location $here
try {
    if ($Question -and $Question.Count -gt 0) {
        & $python 'stage4_agent.py' ($Question -join ' ')
    } else {
        & $python 'stage4_agent.py'
    }
} finally {
    Pop-Location
}
