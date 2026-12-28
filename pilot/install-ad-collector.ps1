# The test server is the sole advertising collector. No PC task can be installed here.
[CmdletBinding()]
param([switch]$Install,[string]$ExpectedPreviousRelease)
$ErrorActionPreference = 'Stop'
if ($Install) {throw 'Advertising collectors are managed on the test server. PC registration is disabled.'}
$taskName = 'RuiyiPilot-Gotonovo-AdRead'
$existing=Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing -and $existing.State -ne 'Disabled') {throw 'Unexpected local advertising task. The test server is the only collector.'}
[pscustomobject]@{Name=$taskName;Owner='test-server';PCEnabled=$false}
