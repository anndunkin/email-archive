# Installs the previous release, imports sample emails, installs the new build over it and checks that nothing changed.
# Usage: packaging\test_upgrade.ps1 <previous version>   (run after the installer is built)
param([string]$From)
$ErrorActionPreference = "Stop"
$v = python -c "import emailarchive; print(emailarchive.__version__)"
$new = (Resolve-Path "dist-installer\EmailArchiveSetup-$v.exe").Path
$old = Join-Path $env:RUNNER_TEMP "EmailArchiveSetup-$From.exe"
Invoke-WebRequest "https://github.com/anndunkin/email-archive/releases/download/v$From/EmailArchiveSetup-$From.exe" -OutFile $old
$dir = Join-Path $env:RUNNER_TEMP "EAupgrade"
$data = Join-Path $env:RUNNER_TEMP "EAupgradeData"
New-Item -ItemType Directory -Force $data | Out-Null
$env:EMAILARCHIVE_HOME = $data
$url = "http://127.0.0.1:8765"
$h = @{"X-Requested-With" = "emailarchive"}

function Install-App($setup) {
  $p = Start-Process $setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/DIR=`"$dir`"" -Wait -PassThru
  if ($p.ExitCode -ne 0) { throw "$setup failed with exit code $($p.ExitCode)" }
}
function Start-App($version) {
  $p = Start-Process "$dir\EmailArchive.exe" -ArgumentList "--no-browser" -PassThru
  $info = $null
  for ($i = 0; $i -lt 60 -and -not $info; $i++) { Start-Sleep 1; try { $info = Invoke-RestMethod "$url/api/info" -Headers $h } catch {} }
  if (-not $info) { if (Test-Path "$data\error.log") { Get-Content "$data\error.log" }; throw "$version did not start" }
  if ($info.version -ne $version) { throw "expected $version, running $($info.version)" }
  Invoke-RestMethod -Method Post "$url/api/location/home" -ContentType "application/json" -Body '{"allow_local":true}' -Headers $h | Out-Null
  $p
}
function Get-Archive {
  $s = foreach ($q in "search?limit=200", "contacts", "addresses", "sources") {
    $r = Invoke-RestMethod "$url/api/$q" -Headers $h
    $r | ConvertTo-Json -Depth 10 -Compress
  }
  $f = Get-ChildItem "$data\store" -Recurse -File | Sort-Object FullName | ForEach-Object { "$($_.FullName) $((Get-FileHash $_.FullName).Hash)" }
  if (-not $f) { throw "no archive files were saved" }
  ($s + $f) -join "`n"
}

Install-App $old
$p = Start-App $From
foreach ($f in "dist-list.pst", "pstsdk-submessage.pst", "pstd-inline-cid.pst") {
  $body = @{path = (Resolve-Path "tests\fixtures\$f").Path} | ConvertTo-Json
  $job = (Invoke-RestMethod -Method Post "$url/api/ingest/path" -ContentType "application/json" -Body $body -Headers $h).job
  for ($i = 0; $i -lt 60; $i++) { Start-Sleep 1; $j = Invoke-RestMethod "$url/api/jobs/$job" -Headers $h; if ($j.status -in "done", "error") { break } }
  if ($j.status -ne "done") { throw "import of $f failed" }
}
$info = Invoke-RestMethod "$url/api/info" -Headers $h
if ($info.messages -lt 1 -or $info.contacts -lt 1) { throw "nothing was imported" }
$before = Get-Archive
$entered = @{remote_link = "https://ug.link/someid"; remote_username = "someone"; remote_path = "/Shared/Mail"}
Invoke-RestMethod -Method Post "$url/api/settings" -ContentType "application/json" -Body ($entered | ConvertTo-Json) -Headers $h | Out-Null
Stop-Process $p -Force; Start-Sleep 2

Install-App $new
$dlls = @(Get-ChildItem "$dir\_internal" -Filter "python3*.dll" | Where-Object Name -ne "python3.dll")
$expected = python -c "import sys; print('python%d%d.dll' % sys.version_info[:2])"
if ($dlls.Count -ne 1 -or $dlls[0].Name -ne $expected) { throw "expected only $expected after the upgrade, found: $($dlls.Name -join ', ')" }
$p = Start-App $v
$saved = Invoke-RestMethod "$url/api/settings" -Headers $h
foreach ($k in $entered.Keys) { if ($saved.$k -ne $entered[$k]) { throw "the setting $k was lost in the upgrade" } }
if ((Get-Archive) -ne $before) { throw "the archive changed during the upgrade" }
if ((Invoke-RestMethod "$url/api/info" -Headers $h).update_needed) { throw "the archive update is offered again" }  # done since 1.3.0; it can still be run
$job = (Invoke-RestMethod -Method Post "$url/api/update" -Headers $h).job
for ($i = 0; $i -lt 60; $i++) { Start-Sleep 1; $j = Invoke-RestMethod "$url/api/jobs/$job" -Headers $h; if ($j.status -ne "running") { break } }
if ($j.status -ne "done") { throw "the archive update failed: $($j.error)" }
if ((Invoke-RestMethod "$url/api/info" -Headers $h).update_needed) { throw "the archive update is still offered" }
if (@((Invoke-RestMethod "$url/api/search?limit=200" -Headers $h).results).Count -ne $info.messages) { throw "emails were lost" }
Stop-Process $p -Force; Start-Sleep 2
Start-Process "$dir\unins000.exe" -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait
Start-Sleep 3
if (Test-Path "$dir\EmailArchive.exe") { throw "uninstall left the exe" }
if (-not (Test-Path "$data\index.db")) { throw "uninstall removed the index" }
Write-Host "PASS: upgraded $From to $v; $($info.messages) emails and $($info.contacts) contacts unchanged, $($dlls[0].Name) $($dlls[0].VersionInfo.ProductVersion)"
