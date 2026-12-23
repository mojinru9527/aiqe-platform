$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot "pr-status-checks.ps1")

function New-CheckRun([string]$Name, [string]$Conclusion = "SUCCESS", [string]$Status = "COMPLETED") {
    [pscustomobject]@{ name = $Name; status = $Status; conclusion = $Conclusion }
}

function Assert-Blocked([string]$Reason, [object[]]$Rollup, [string[]]$Contexts = @(), [switch]$Legacy) {
    try {
        Get-PrStatusChecks -Rollup $Rollup -RequiredContexts $Contexts -HasDeliveryWorkflow:$Legacy `
            -RequireSuccessfulChecks | Out-Null
    } catch {
        if ($_.Exception.Message -notlike "Required check * is not successful:*") { throw }
        return
    }
    throw "Unexpected pass for $Reason"
}

$backend = New-CheckRun "后端全新检出与全量回归"
$frontend = New-CheckRun "前端全新检出与全量回归"
$pair = @($backend, $frontend)
$legacyName = "AI/Git 交付策略"
$external = [pscustomobject]@{ context = "External"; state = "SUCCESS" }

$preview = @(Get-PrStatusChecks -Rollup @() -RequiredContexts @("Extra"))
if ($preview.Count -ne 3 -or ($preview | Where-Object { $_.Status -ne "MISSING" })) {
    throw "The draft audit must list every missing check"
}
$current = @(Get-PrStatusChecks -Rollup ($pair + $external) -RequiredContexts $pair.name -RequireSuccessfulChecks)
if ($current.Count -ne 2) { throw "The current two checks must be unique" }
$expanded = @(Get-PrStatusChecks -Rollup ($pair + (New-CheckRun $legacyName) + $external) `
    -RequiredContexts @("External", $legacyName, "External") -HasDeliveryWorkflow -RequireSuccessfulChecks)
if ($expanded.Count -ne 4) { throw "Expected two jobs, the legacy workflow and an external status" }

Assert-Blocked "empty rollup" @()
Assert-Blocked "missing frontend" @($backend)
Assert-Blocked "pending" @($backend, (New-CheckRun $frontend.name "" "IN_PROGRESS"))
foreach ($result in @("FAILURE", "SKIPPED", "CANCELLED", "NEUTRAL", "TIMED_OUT")) {
    Assert-Blocked $result @($frontend, (New-CheckRun $backend.name $result))
}
Assert-Blocked "new required job" $pair @("New gate")
Assert-Blocked "required legacy job" $pair @($legacyName)
Assert-Blocked "legacy workflow still tracked" $pair -Legacy
Assert-Blocked "legacy workflow ran and failed" ($pair + (New-CheckRun $legacyName "FAILURE"))
Assert-Blocked "duplicate check" ($pair + $backend)
Assert-Blocked "name collision" ($pair + [pscustomobject]@{ context = $frontend.name; state = "SUCCESS" })
Assert-Blocked "substituted status" @($backend, [pscustomobject]@{ context = $frontend.name; state = "SUCCESS" })
Assert-Blocked "external failure" ($pair + [pscustomobject]@{ context = "External"; state = "FAILURE" }) @("External")
Write-Output "PASS: current, legacy, external, missing, pending, unsuccessful and ambiguous checks"
