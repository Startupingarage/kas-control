#Requires -Version 5.1
<#
.SYNOPSIS
Verifies Kas Control release files against paired .sha256 files or SHA256SUMS.
.EXAMPLE
.\tools\verify-release.ps1 -Tag v4.0
.EXAMPLE
.\tools\verify-release.ps1 --local 'C:\Downloads'
.NOTES
Set GITHUB_TOKEN for private GitHub releases.
Exit codes: 0 all verified or unchecked, 1 mismatch (or unchecked with -Strict), 2 error.
Large assets download for minutes on slow links; progress goes to the host.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateNotNullOrEmpty()]
    [string] $Tag = 'v4.0',

    # In a PowerShell command, --local is parsed as text before the directory.
    [Parameter(Position = 1)]
    [Alias('-local')]
    [ValidateNotNullOrEmpty()]
    [string] $Local,

    # Treat files without any checksum as a failure.
    [switch] $Strict
)

$ErrorActionPreference = 'Stop'
$tempFile = $null
$savedSecurityProtocol = $null
$exitCode = 0

function Get-AssetPath([string] $Name) {
    $asset = $assets[$Name]
    if ($Local) {
        return $asset
    }

    # Host output, not pipeline output: keeps the ok/mismatch lines parseable.
    Write-Host "downloading $Name ..."
    Invoke-WebRequest @requestOptions -Uri "$releasesUrl/assets/$asset" -Headers $binaryHeaders -OutFile $tempFile
    return $tempFile
}

try {
    $assets = [hashtable]::new([StringComparer]::Ordinal)
    if ($Local) {
        if (-not (Test-Path -LiteralPath $Local -PathType Container)) {
            throw "Local directory does not exist: $Local"
        }
        foreach ($file in (Get-ChildItem -LiteralPath $Local -File -Force)) {
            $assets[$file.Name] = $file.FullName
        }
    } else {
        if ($Tag -ceq '--local') {
            throw 'Specify a directory after --local.'
        }

        $savedSecurityProtocol = [Net.ServicePointManager]::SecurityProtocol
        if ($savedSecurityProtocol -ne [Net.SecurityProtocolType]::SystemDefault) {
            [Net.ServicePointManager]::SecurityProtocol = $savedSecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        }

        $ProgressPreference = 'SilentlyContinue'
        $requestOptions = @{
            UseBasicParsing = $true
            TimeoutSec = 60
        }
        $jsonHeaders = @{ Accept = 'application/vnd.github+json' }
        if ($env:GITHUB_TOKEN) {
            $jsonHeaders.Authorization = "Bearer $env:GITHUB_TOKEN"
        }
        $binaryHeaders = $jsonHeaders.Clone()
        $binaryHeaders.Accept = 'application/octet-stream'

        $releasesUrl = 'https://api.github.com/repos/Startupingarage/kas-control/releases'
        $encodedTag = [Uri]::EscapeDataString($Tag)
        $release = Invoke-RestMethod @requestOptions -Uri "$releasesUrl/tags/$encodedTag" -Headers $jsonHeaders
        $page = 1
        do {
            $batch = Invoke-RestMethod @requestOptions -Uri "$releasesUrl/$($release.id)/assets?per_page=100&page=$page" -Headers $jsonHeaders
            foreach ($asset in $batch) {
                $assets[$asset.name] = $asset.id
            }
            $page++
        } while ($batch.Count -eq 100)
        $tempFile = [IO.Path]::GetTempFileName()
    }

    # Shared SHA256SUMS / SHA256SUMS.txt cover files without a paired .sha256.
    $sumsNames = @('SHA256SUMS', 'SHA256SUMS.txt')
    $sums = @{}
    foreach ($sumsName in $sumsNames) {
        if ($assets.ContainsKey($sumsName)) {
            foreach ($sumsLine in (Get-Content -LiteralPath (Get-AssetPath $sumsName) -Encoding UTF8)) {
                if ($sumsLine -match '^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$' -and -not $sums.ContainsKey($Matches[2])) {
                    $sums[$Matches[2]] = $Matches[1]
                }
            }
        }
    }

    foreach ($entry in ($assets.GetEnumerator() | Sort-Object -Property Key -CaseSensitive)) {
        $name = $entry.Key
        if ($name.EndsWith('.sha256', [StringComparison]::Ordinal) -or $sumsNames -contains $name) {
            continue
        }

        $checksumName = "$name.sha256"
        $expected = $null
        if ($assets.ContainsKey($checksumName)) {
            $line = Get-Content -LiteralPath (Get-AssetPath $checksumName) -Encoding UTF8 -TotalCount 1
            if ($line -match '^\s*([0-9a-fA-F]{64})(?=\s|$)') {
                $expected = $Matches[1]
            }
        } elseif ($sums.ContainsKey($name)) {
            $expected = $sums[$name]
        } else {
            Write-Output "no-checksum $name"
            if ($Strict) {
                $exitCode = 1
            }
            continue
        }

        if ($expected) {
            $actual = (Get-FileHash -LiteralPath (Get-AssetPath $name) -Algorithm SHA256).Hash
            if ($actual -ieq $expected) {
                Write-Output "ok $name"
                continue
            }
        }

        Write-Output "mismatch $name"
        $exitCode = 1
    }
} catch {
    Write-Error -Message $_.Exception.Message -ErrorAction Continue
    $exitCode = 2
} finally {
    if ($tempFile) {
        Remove-Item -LiteralPath $tempFile -ErrorAction SilentlyContinue
    }
    if ($null -ne $savedSecurityProtocol) {
        [Net.ServicePointManager]::SecurityProtocol = $savedSecurityProtocol
    }
}

exit $exitCode
