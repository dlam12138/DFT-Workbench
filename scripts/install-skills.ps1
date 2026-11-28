[CmdletBinding()]
param(
    [ValidateSet("codex", "dsh", "both")]
    [string]$Target,
    [string]$ProjectRoot = (Get-Location).Path,
    [string]$DshHome = $(if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $HOME ".dsh" }),
    [string]$Skill = "vasp-research-workflow",
    # TargetDir is the exact directory that will contain this Skill's files.
    [string]$TargetDir,
    [switch]$Codex,
    [switch]$Dsh,
    [switch]$List,
    [switch]$Check,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$ManifestName = "manifest.json"
$KnownPublicSkillIds = @("vasp-research-workflow", "vasp-sumo-plots", "vasp-origin-tutorial-plots")

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw "DFT Workbench skill installation is supported only on Windows."
}
if ($List -and $Check) { throw "Use either -List or -Check, not both." }
if ($Force -and ($List -or $Check)) { throw "-Force applies only to installation." }
if ($TargetDir -and ($Target -or $Codex -or $Dsh)) {
    throw "Use -TargetDir by itself; do not combine it with -Target, -Codex, or -Dsh."
}
if ($TargetDir -and ((Split-Path -Leaf ([System.IO.Path]::GetFullPath($TargetDir))) -ine $Skill)) {
    throw "-TargetDir must name the exact directory for the selected Skill."
}
if (($Codex -or $Dsh) -and $Target) {
    throw "Use either -Target or the named -Codex/-Dsh switches."
}

$projectRootFull = [System.IO.Path]::GetFullPath($ProjectRoot)
$skillsRoot = Join-Path $projectRootFull "skills"
if (-not (Test-Path -LiteralPath $skillsRoot -PathType Container)) {
    throw "Skills directory not found under ProjectRoot."
}

function Assert-NoReparseComponents {
    param([Parameter(Mandatory = $true)][string]$Path)

    $full = [System.IO.Path]::GetFullPath($Path)
    if ($full.StartsWith("\\?\", [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Extended device paths are not accepted by the skill installer."
    }
    $root = [System.IO.Path]::GetPathRoot($full)
    if (-not $root) { throw "A fully qualified Windows path is required." }
    $parts = $full.Substring($root.Length) -split "[\\/]"
    $current = $root
    for ($i = 0; $i -lt $parts.Length; $i++) {
        $part = $parts[$i]
        if (-not $part) { continue }
        $current = Join-Path $current $part
        $item = $null
        try {
            $item = Get-Item -LiteralPath $current -Force -ErrorAction Stop
        }
        catch {
            if (Test-Path -LiteralPath $current) { throw }
            continue
        }
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Symlinks and junctions are not accepted in installer paths."
        }
        if ($i -lt ($parts.Length - 1) -and -not $item.PSIsContainer) {
            throw "An installer path component is not a directory."
        }
    }
}

function Assert-SafeRelativePath {
    param([Parameter(Mandatory = $true)][string]$RelativePath)

    if (-not $RelativePath -or $RelativePath -match '[\\:*?"<>|]' -or
        $RelativePath.StartsWith("/") -or $RelativePath.EndsWith("/") -or
        [System.IO.Path]::IsPathRooted($RelativePath)) {
        throw "Manifest contains an unsafe relative path."
    }
    $parts = $RelativePath.Split("/")
    foreach ($part in $parts) {
        if (-not $part -or $part -in @(".", "..") -or $part.EndsWith(".") -or $part.EndsWith(" ") -or
            $part -match '^(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$') {
            throw "Manifest contains an unsafe relative path."
        }
    }
}

function Get-CandidateSkillIds {
    $ids = @($KnownPublicSkillIds)
    foreach ($directory in @(Get-ChildItem -LiteralPath $skillsRoot -Directory -Force -ErrorAction Stop)) {
        # Do not inspect the legacy private package or anything below it.
        if ($directory.Name -ceq "dft-vasp-research-workflow") { continue }
        if ($directory.Name -cnotmatch '^[a-z0-9]+(?:-[a-z0-9]+)*$') { continue }
        $manifestPath = Join-Path $directory.FullName $ManifestName
        if ((Test-Path -LiteralPath $manifestPath -PathType Leaf) -and $directory.Name -notin $ids) {
            $ids += $directory.Name
        }
    }
    return ($ids | Sort-Object -Unique)
}

function Get-SkillManifest {
    param([Parameter(Mandatory = $true)][string]$SkillId)

    if ($SkillId -notin @(Get-CandidateSkillIds)) {
        throw "Unknown public Skill ID. Use -List to see registered package candidates."
    }
    $sourceDirectory = Join-Path $skillsRoot $SkillId
    $manifestPath = Join-Path $sourceDirectory $ManifestName
    if (-not (Test-Path -LiteralPath $sourceDirectory -PathType Container) -or
        -not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw "Skill '$SkillId' has no manifest.json and is not registered for installation."
    }
    Assert-NoReparseComponents -Path $sourceDirectory
    Assert-NoReparseComponents -Path $manifestPath

    try {
        $manifestText = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8
        $manifest = ConvertFrom-Json -InputObject $manifestText -ErrorAction Stop
    }
    catch {
        throw "Skill manifest is not valid JSON."
    }
    if ($manifest.package_id -cne $SkillId -or $manifest.redistribution -cne "public" -or
        -not $manifest.version -or -not $manifest.verified_at) {
        throw "Skill manifest identity, public redistribution status, version, or verification date is invalid."
    }
    $declared = @($manifest.files)
    if ($declared.Count -lt 1 -or $declared.Count -gt 256) {
        throw "Skill manifest file list is empty or exceeds the installer limit."
    }

    $seen = @{}
    $expectedHashes = @{}
    $manifestEntryCount = 0
    foreach ($entry in $declared) {
        if ($null -eq $entry -or -not $entry.path -or -not $entry.purpose) {
            throw "Each manifest file entry must have a path and purpose."
        }
        $relative = [string]$entry.path
        Assert-SafeRelativePath -RelativePath $relative
        if ($seen.ContainsKey($relative)) { throw "Skill manifest contains a duplicate file path." }
        $seen[$relative] = $true

        if ($relative -ceq $ManifestName) {
            $manifestEntryCount++
            if ($null -ne $entry.sha256 -and [string]$entry.sha256) {
                throw "The manifest's own SHA-256 must be null; the installer verifies it against the source manifest bytes."
            }
        }
        else {
            if ([string]$entry.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                [string]$entry.sha256_crlf -cnotmatch '^[0-9a-f]{64}$') {
                throw "Each payload file must declare lowercase LF and CRLF SHA-256 digests."
            }
            $sourcePath = Join-Path $sourceDirectory ($relative.Replace('/', [System.IO.Path]::DirectorySeparatorChar))
            Assert-NoReparseComponents -Path $sourcePath
            if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf)) {
                throw "A manifest-listed source file is missing."
            }
            $sourceItem = Get-Item -LiteralPath $sourcePath -Force
            if ($sourceItem.PSIsContainer -or
                ($sourceItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Manifest-listed source paths must be regular files, not directories or links."
            }
            $sourceHash = (Get-FileHash -LiteralPath $sourcePath -Algorithm SHA256).Hash.ToLowerInvariant()
            $declaredHashes = @([string]$entry.sha256, [string]$entry.sha256_crlf)
            if ($sourceHash -cnotin $declaredHashes) {
                throw "A manifest-listed source file does not match a declared SHA-256."
            }
            $expectedHashes[$relative] = $declaredHashes
        }
    }
    if ($manifestEntryCount -ne 1) {
        throw "Skill manifest must list manifest.json exactly once."
    }
    $expectedHashes[$ManifestName] = @((Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant())

    return [pscustomobject]@{
        SkillId = $SkillId
        SourceDirectory = $sourceDirectory
        ManifestPath = $manifestPath
        Manifest = $manifest
        Entries = $declared
        ExpectedHashes = $expectedHashes
    }
}

function Get-SelectedTargetRoots {
    if ($TargetDir) {
        return [System.IO.Path]::GetFullPath($TargetDir)
    }
    if ($Codex -and $Dsh) { $selection = "both" }
    elseif ($Codex) { $selection = "codex" }
    elseif ($Dsh) { $selection = "dsh" }
    elseif ($Target) { $selection = $Target }
    else { $selection = "both" }

    $roots = @()
    if ($selection -in @("codex", "both")) {
        $roots += [System.IO.Path]::GetFullPath((Join-Path $projectRootFull ".agents\skills"))
    }
    if ($selection -in @("dsh", "both")) {
        $roots += [System.IO.Path]::GetFullPath((Join-Path $DshHome "skills"))
    }
    return $roots
}

function Get-TargetDirectories {
    param(
        [Parameter(Mandatory = $true)][string]$SkillId,
        [Parameter(Mandatory = $true)][string[]]$Roots
    )

    if ($TargetDir) { return $Roots }
    $destinations = @()
    foreach ($root in $Roots) { $destinations += Join-Path $root $SkillId }
    return $destinations
}

function Get-TreeFilePaths {
    param([Parameter(Mandatory = $true)][string]$Directory)

    $root = [System.IO.Path]::GetFullPath($Directory).TrimEnd("\", "/")
    $stack = New-Object 'System.Collections.Generic.Stack[string]'
    $stack.Push($root)
    $files = New-Object 'System.Collections.Generic.List[string]'
    while ($stack.Count -gt 0) {
        $current = $stack.Pop()
        foreach ($item in @(Get-ChildItem -LiteralPath $current -Force -ErrorAction Stop)) {
            if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Installed Skill tree contains a symlink or junction."
            }
            if ($item.PSIsContainer) {
                $stack.Push($item.FullName)
            }
            else {
                $relative = $item.FullName.Substring($root.Length).TrimStart("\", "/").Replace("\", "/")
                $files.Add($relative)
            }
        }
    }
    return $files.ToArray()
}

function Assert-InstallMatchesManifest {
    param(
        [Parameter(Mandatory = $true)]$Package,
        [Parameter(Mandatory = $true)][string]$Directory
    )

    if (-not (Test-Path -LiteralPath $Directory -PathType Container)) {
        throw "Skill install directory is missing."
    }
    Assert-NoReparseComponents -Path $Directory
    $actualFiles = @(Get-TreeFilePaths -Directory $Directory)
    $expectedFiles = @($Package.Entries | ForEach-Object { [string]$_.path })
    $differences = @(Compare-Object -ReferenceObject $expectedFiles -DifferenceObject $actualFiles -CaseSensitive)
    if ($differences.Count -gt 0) {
        throw "Installed Skill file set does not exactly match manifest.json."
    }
    foreach ($relative in $expectedFiles) {
        $path = Join-Path $Directory ($relative.Replace('/', [System.IO.Path]::DirectorySeparatorChar))
        Assert-NoReparseComponents -Path $path
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "A manifest-listed installed file is missing."
        }
        $actualHash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -cnotin $Package.ExpectedHashes[$relative]) {
            throw "An installed file does not match its expected SHA-256."
        }
    }
}

function Remove-InstallerStage {
    param([string]$Path)

    if ($Path -and (Test-Path -LiteralPath $Path -PathType Container)) {
        Assert-NoReparseComponents -Path $Path
        $null = Get-TreeFilePaths -Directory $Path
        Remove-Item -LiteralPath $Path -Recurse -Force
    }
}

function Move-InstallerDirectory {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    for ($attempt = 0; $attempt -lt 4; $attempt++) {
        try {
            [System.IO.Directory]::Move($Source, $Destination)
            return
        }
        catch {
            if ($attempt -eq 3) { throw }
            Start-Sleep -Milliseconds (50 * ($attempt + 1))
        }
    }
}

function Install-SkillPackage {
    param(
        [Parameter(Mandatory = $true)]$Package,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    $destinationFull = [System.IO.Path]::GetFullPath($Destination)
    $sourceFull = [System.IO.Path]::GetFullPath($Package.SourceDirectory).TrimEnd("\", "/")
    $destinationTrimmed = $destinationFull.TrimEnd("\", "/")
    $sourcePrefix = $sourceFull + [System.IO.Path]::DirectorySeparatorChar
    $destinationPrefix = $destinationTrimmed + [System.IO.Path]::DirectorySeparatorChar
    if ($destinationTrimmed.Equals($sourceFull, [System.StringComparison]::OrdinalIgnoreCase) -or
        $sourceFull.StartsWith($destinationPrefix, [System.StringComparison]::OrdinalIgnoreCase) -or
        $destinationTrimmed.StartsWith($sourcePrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Destination must not overlap the package source directory."
    }
    $parent = Split-Path -Parent $destinationFull
    if (-not $parent) { throw "Destination must have a parent directory." }
    Assert-NoReparseComponents -Path $parent
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Assert-NoReparseComponents -Path $parent

    $destinationExists = Test-Path -LiteralPath $destinationFull
    if ($destinationExists) {
        $existing = Get-Item -LiteralPath $destinationFull -Force
        if (-not $existing.PSIsContainer) { throw "Destination exists and is not a directory." }
        Assert-NoReparseComponents -Path $destinationFull
        $null = Get-TreeFilePaths -Directory $destinationFull
        if (-not $Force) { throw "Destination already exists; refusing to overwrite. Use -Force to stage a replacement." }
    }

    $token = [Guid]::NewGuid().ToString("N")
    $stage = Join-Path $parent ("." + $Package.SkillId + ".stage-" + $token)
    $backup = Join-Path $parent ("." + $Package.SkillId + ".backup-" + $token)
    $failed = Join-Path $parent ("." + $Package.SkillId + ".failed-" + $token)
    $oldMoved = $false
    $newMoved = $false

    try {
        New-Item -ItemType Directory -Path $stage | Out-Null
        foreach ($entry in $Package.Entries) {
            $relative = [string]$entry.path
            $sourcePath = Join-Path $Package.SourceDirectory ($relative.Replace('/', [System.IO.Path]::DirectorySeparatorChar))
            $stagedPath = Join-Path $stage ($relative.Replace('/', [System.IO.Path]::DirectorySeparatorChar))
            Assert-NoReparseComponents -Path $sourcePath
            if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf)) {
                throw "A manifest-listed source file disappeared during installation."
            }
            $stagedParent = Split-Path -Parent $stagedPath
            if (-not (Test-Path -LiteralPath $stagedParent -PathType Container)) {
                New-Item -ItemType Directory -Path $stagedParent -Force | Out-Null
            }
            Copy-Item -LiteralPath $sourcePath -Destination $stagedPath
        }
        Assert-InstallMatchesManifest -Package $Package -Directory $stage

        if ($destinationExists) {
            Move-InstallerDirectory -Source $destinationFull -Destination $backup
            $oldMoved = $true
        }
        Move-InstallerDirectory -Source $stage -Destination $destinationFull
        $newMoved = $true
        Assert-InstallMatchesManifest -Package $Package -Directory $destinationFull

        if ($oldMoved) {
            Write-Output "Installed $($Package.SkillId) -> $destinationFull"
            Write-Output "Previous directory preserved at $backup"
        }
        else {
            Write-Output "Installed $($Package.SkillId) -> $destinationFull"
        }
    }
    catch {
        $failure = $_
        if ($newMoved -and (Test-Path -LiteralPath $destinationFull -PathType Container)) {
            try { Move-InstallerDirectory -Source $destinationFull -Destination $failed }
            catch { Write-Warning "Could not move the failed new copy; inspect the destination and preserved backup." }
        }
        if ($oldMoved -and (Test-Path -LiteralPath $backup -PathType Container) -and
            -not (Test-Path -LiteralPath $destinationFull)) {
            try { Move-InstallerDirectory -Source $backup -Destination $destinationFull }
            catch { Write-Warning "Original directory remains preserved at $backup and could not be restored automatically." }
        }
        try { Remove-InstallerStage -Path $stage } catch { Write-Warning "Staging directory was preserved at $stage." }
        if (Test-Path -LiteralPath $failed -PathType Container) {
            Write-Warning "Failed replacement was preserved at $failed."
        }
        throw $failure
    }
}

function Get-ListTargetText {
    param([string]$SkillId)

    if ($TargetDir) {
        if ($SkillId -eq $Skill) { return [System.IO.Path]::GetFullPath($TargetDir) }
        return "(use -TargetDir for selected Skill)"
    }
    $roots = @(Get-SelectedTargetRoots)
    $paths = @(Get-TargetDirectories -SkillId $SkillId -Roots $roots)
    return ($paths -join "; ")
}

if ($List) {
    foreach ($candidate in @(Get-CandidateSkillIds)) {
        $manifestPath = Join-Path (Join-Path $skillsRoot $candidate) $ManifestName
        if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
            try {
                $null = Get-SkillManifest -SkillId $candidate
                $state = "registered"
            }
            catch { $state = "not installable: manifest validation failed" }
        }
        else {
            $state = "not registered: manifest.json missing"
        }
        Write-Output ("{0}`t{1}`t{2}" -f $candidate, $state, (Get-ListTargetText -SkillId $candidate))
    }
    exit 0
}

$packageInfo = Get-SkillManifest -SkillId $Skill
$targetRoots = @(Get-SelectedTargetRoots)
$destinations = @(Get-TargetDirectories -SkillId $Skill -Roots $targetRoots)
if ($Check) {
    foreach ($destination in $destinations) {
        Assert-InstallMatchesManifest -Package $packageInfo -Directory $destination
        Write-Output "Check passed: $destination"
    }
    exit 0
}

# Preflight every selected destination before changing any of them.
foreach ($destination in $destinations) {
    $sourceFull = [System.IO.Path]::GetFullPath($packageInfo.SourceDirectory).TrimEnd("\", "/")
    $destinationFull = [System.IO.Path]::GetFullPath($destination).TrimEnd("\", "/")
    $sourcePrefix = $sourceFull + [System.IO.Path]::DirectorySeparatorChar
    $destinationPrefix = $destinationFull + [System.IO.Path]::DirectorySeparatorChar
    if ($destinationFull.Equals($sourceFull, [System.StringComparison]::OrdinalIgnoreCase) -or
        $sourceFull.StartsWith($destinationPrefix, [System.StringComparison]::OrdinalIgnoreCase) -or
        $destinationFull.StartsWith($sourcePrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Destination must not overlap the package source directory."
    }
    $parent = Split-Path -Parent ([System.IO.Path]::GetFullPath($destination))
    Assert-NoReparseComponents -Path $parent
    if (Test-Path -LiteralPath $destination) {
        $item = Get-Item -LiteralPath $destination -Force
        if (-not $item.PSIsContainer) { throw "Destination exists and is not a directory." }
        Assert-NoReparseComponents -Path $destination
        $null = Get-TreeFilePaths -Directory $destination
        if (-not $Force) { throw "Destination already exists; refusing to overwrite. Use -Force to stage a replacement." }
    }
}
foreach ($destination in $destinations) {
    Install-SkillPackage -Package $packageInfo -Destination $destination
}
