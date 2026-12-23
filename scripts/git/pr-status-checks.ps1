function Get-PrStatusChecks {
    [CmdletBinding()]
    param(
        [AllowEmptyCollection()] [object[]]$Rollup,
        [AllowEmptyCollection()] [string[]]$RequiredContexts,
        [switch]$HasDeliveryWorkflow,
        [switch]$RequireSuccessfulChecks
    )

    # 两项主干作业始终必须是 CheckRun，不能由重名的外部状态代替。
    $jobs = @("后端全新检出与全量回归", "前端全新检出与全量回归")
    $delivery = "AI/Git 交付策略"
    $runs = @($Rollup | Where-Object { $_ -and $_.PSObject.Properties.Name -contains "name" })
    $statuses = @($Rollup | Where-Object { $_ -and $_.PSObject.Properties.Name -contains "context" })
    if ($HasDeliveryWorkflow -or $delivery -cin $RequiredContexts -or
        ($runs | Where-Object { $_.name -ceq $delivery })) {
        $jobs += $delivery
    }
    $names = @($jobs)
    foreach ($context in $RequiredContexts) {
        if ($context -and $context -cnotin $names) { $names += $context }
    }

    foreach ($name in $names) {
        $matchesByName = @($runs | Where-Object { $_.name -ceq $name })
        $external = @($statuses | Where-Object { $_.context -ceq $name })
        $status = $conclusion = "MISSING"
        if ($matchesByName.Count -eq 1) {
            $status = [string]$matchesByName[0].status
            $conclusion = [string]$matchesByName[0].conclusion
        } elseif ($name -cnotin $jobs -and $external.Count -eq 1) {
            $conclusion = [string]$external[0].state
            $status = if ($conclusion -eq "PENDING") { "IN_PROGRESS" } else { "COMPLETED" }
        }
        if ($matchesByName.Count + $external.Count -gt 1) {
            $status = $conclusion = "AMBIGUOUS"
        }
        if ($RequireSuccessfulChecks -and ($status -cne "COMPLETED" -or $conclusion -cne "SUCCESS")) {
            throw "Required check '$name' is not successful: status=$status conclusion=$conclusion"
        }
        [pscustomobject]@{ Name = $name; Status = $status; Conclusion = $conclusion }
    }
}
