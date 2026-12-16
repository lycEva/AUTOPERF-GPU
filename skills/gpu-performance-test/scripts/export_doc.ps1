param([Parameter(Mandatory=$true)][string]$Source,[Parameter(Mandatory=$true)][string]$Destination,[string]$Proof)
$ErrorActionPreference = "Stop"
$src=(Resolve-Path -LiteralPath $Source).Path
$out=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination)
if ([IO.Path]::GetExtension($src) -ne '.docx' -or [IO.Path]::GetExtension($out) -ne '.doc' -or (Test-Path -LiteralPath $out)){throw 'Expected local DOCX and a new DOC path'}
if ($Proof) {
 $pdf=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Proof)
 if ([IO.Path]::GetExtension($pdf) -ne '.pdf' -or (Test-Path -LiteralPath $pdf)){throw 'Expected new PDF path'}
}
$app=$null
$d=$null
try {
 try {$app=New-Object -ComObject KWPS.Application} catch {$app=New-Object -ComObject Word.Application}
 if ($app.Documents.Count -gt 0){throw 'Need a separate Office instance'}
 $app.Visible=$false
 $app.DisplayAlerts=0
 $app.AutomationSecurity=3
 $d=$app.Documents.Open($src,$false,$true,$false)
 $imgs=$d.InlineShapes.Count
 $tables=$d.Tables.Count
 $d.SaveAs([ref]$out,[ref]0)
 $d.Close(0)
 $d=$null
 $d=$app.Documents.Open($out,$false,$true,$false)
 if ($imgs -ne $d.InlineShapes.Count -or $tables -ne $d.Tables.Count){throw 'DOC round trip mismatch'}
 if($Proof){$d.ExportAsFixedFormat($pdf,17)}
 Write-Output "Verified tables=$tables images=$imgs pages=$($d.ComputeStatistics(2))"
} finally {
 if ($d){$d.Close(0)}
 if ($app -and $app.Documents.Count -eq 0){$app.Quit()}
}
$magic=[BitConverter]::ToString([IO.File]::ReadAllBytes($out),0,8)
if ($magic -ne 'D0-CF-11-E0-A1-B1-1A-E1'){throw 'Not binary Word DOC'}

