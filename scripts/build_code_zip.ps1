param(
    [string]$Output = "수출입금융_에이전트_코드.zip"
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$staging = Join-Path $root ".submission-staging"
$outputPath = if ([IO.Path]::IsPathRooted($Output)) { $Output } else { Join-Path $root $Output }

if (-not $staging.StartsWith($root + "\", [StringComparison]::OrdinalIgnoreCase)) {
    throw "임시 경로가 프로젝트 밖입니다."
}
if (Test-Path -LiteralPath $staging) {
    Remove-Item -LiteralPath $staging -Recurse -Force
}
New-Item -ItemType Directory -Path $staging | Out-Null

$excludedDirectories = @("runtime", "__pycache__", ".pytest_cache", ".git", ".submission-staging")
$excludedFiles = @(".env", "kb_trade_finance.html", ".DS_Store", "Thumbs.db", [IO.Path]::GetFileName($outputPath))

Get-ChildItem -LiteralPath $root -Recurse -Force -File | Where-Object {
    $relative = $_.FullName.Substring($root.Length + 1)
    $parts = $relative -split "[\\/]"
    -not ($parts | Where-Object { $_ -in $excludedDirectories }) -and
    $_.Name -notin $excludedFiles -and
    -not ($_.Name -like ".env.*" -and $_.Name -ne ".env.example") -and
    $_.Extension -notin @(".pyc", ".pyo", ".log", ".jsonl", ".zip", ".pem", ".key")
} | ForEach-Object {
    $relative = $_.FullName.Substring($root.Length + 1)
    $destination = Join-Path $staging $relative
    New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
    Copy-Item -LiteralPath $_.FullName -Destination $destination
}

if (Test-Path -LiteralPath $outputPath) {
    Remove-Item -LiteralPath $outputPath -Force
}
Compress-Archive -Path (Join-Path $staging "*") -DestinationPath $outputPath -CompressionLevel Optimal
Remove-Item -LiteralPath $staging -Recurse -Force
Write-Output $outputPath
