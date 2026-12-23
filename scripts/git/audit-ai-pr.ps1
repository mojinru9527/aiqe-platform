[CmdletBinding()]
param(
    [string]$RepositoryPath = (Get-Location).Path,
    [int]$PrNumber,
    [ValidateSet("direct", "agent-team")]
    [string]$ExpectedWorkflow,
    [ValidateSet("claude", "codex", "DeepSeek_Harness", "human")]
    [string]$ExpectedExecutor,
    [ValidateSet("claude", "codex", "DeepSeek_Harness", "human", "agent-team")]
    [string]$ExpectedOwner,
    [switch]$RequireSuccessfulChecks
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

. (Join-Path $PSScriptRoot "pr-status-checks.ps1")

function Invoke-CheckedGit {
    param([string]$Path, [string[]]$Arguments)
    $output = @(& git -C $Path @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "git $($Arguments -join ' ') failed in ${Path}: $($output -join [Environment]::NewLine)"
    }
    return $output
}

function Invoke-CheckedGh {
    param([string[]]$Arguments)
    # gh 输出为 UTF-8（中文 check 名如「后端全新检出与全量回归」不转义）。
    # Windows 默认按 OEM 代码页（GBK）解码外部程序输出，会破坏 JSON 字节流，
    # 导致 ConvertFrom-Json 在 statusCheckRollup 处解析失败（v331 实测）。
    # 因此临时把控制台输出编码切到 UTF-8，读完后恢复。
    $previousEncoding = [Console]::OutputEncoding
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    try {
        # gh 可在成功时向 stderr 打印等待评审的提示。只解析 stdout 中的 JSON。
        $output = @(& gh @Arguments)
    }
    finally {
        [Console]::OutputEncoding = $previousEncoding
    }
    if ($LASTEXITCODE -ne 0) {
        throw "gh $($Arguments -join ' ') failed: $($output -join [Environment]::NewLine)"
    }
    return ($output -join [Environment]::NewLine)
}

function Test-PathInScope {
    param([string]$Path, [string[]]$Scope)
    $normalizedPath = $Path.Replace("\", "/")
    if ($normalizedPath.StartsWith("./")) { $normalizedPath = $normalizedPath.Substring(2) }
    foreach ($entry in $Scope) {
        $normalizedScope = $entry.Replace("\", "/").Trim()
        if ($normalizedScope.StartsWith("./")) { $normalizedScope = $normalizedScope.Substring(2) }
        $normalizedScope = $normalizedScope.TrimEnd("/")
        if ($normalizedScope -eq "*" -or $normalizedPath -eq $normalizedScope -or $normalizedPath.StartsWith("$normalizedScope/", [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }
    return $false
}

$root = (@(Invoke-CheckedGit -Path $RepositoryPath -Arguments @("rev-parse", "--show-toplevel")))[0].Trim()
# Batch 115 起：审计不再强制工作区干净（pre-push hook 在 push 时已执行
# -RequireClean 校验）；审计阶段工作区可能新增证据文件，仅校验元数据与范围。
$verifyArguments = @{
    RepositoryPath = $root
    RequireMetadata = $true
}
if ($ExpectedWorkflow) { $verifyArguments.ExpectedWorkflow = $ExpectedWorkflow }
if ($ExpectedExecutor) { $verifyArguments.ExpectedExecutor = $ExpectedExecutor }
if ($ExpectedOwner) { $verifyArguments.ExpectedOwner = $ExpectedOwner }
$verifyOutput = @(& (Join-Path $PSScriptRoot "verify-ai-worktree.ps1") @verifyArguments)
$verification = $verifyOutput[-1]
# Batch 83 起：Agent Team 交付采用一次总确认（推送+PR+合入），最终审计不再强制完成确认；
# confirm-agent-team-completion.ps1 仅作可选完成证据；直接任务不受影响。

$branch = (@(Invoke-CheckedGit -Path $root -Arguments @("branch", "--show-current")))[0].Trim()
Invoke-CheckedGit -Path $root -Arguments @("fetch", "origin", "--prune") | Out-Null
$upstream = (@(Invoke-CheckedGit -Path $root -Arguments @("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")))[0].Trim()
if ($upstream -ne "origin/$branch") {
    throw "Current branch upstream '$upstream' must be 'origin/$branch'."
}

$head = (@(Invoke-CheckedGit -Path $root -Arguments @("rev-parse", "HEAD")))[0].Trim()
$remoteHead = (@(Invoke-CheckedGit -Path $root -Arguments @("rev-parse", "refs/remotes/origin/$branch")))[0].Trim()
if ($head -ne $remoteHead) {
    throw "Local HEAD '$head' does not match pushed remote HEAD '$remoteHead'."
}

$aheadBehind = ((@(Invoke-CheckedGit -Path $root -Arguments @("rev-list", "--left-right", "--count", "origin/main...HEAD")))[0].Trim() -split "\s+")
if ([int]$aheadBehind[0] -ne 0) {
    throw "Branch is behind origin/main by $($aheadBehind[0]) commit(s); merge origin/main before PR approval."
}

$metadata = Get-Content -Raw -LiteralPath (Join-Path $root ".ai-worktree.json") | ConvertFrom-Json
$scope = @()
foreach ($entry in @($metadata.scope)) {
    $scope += @([string]$entry -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

$prArguments = @("pr", "view")
if ($PrNumber) { $prArguments += [string]$PrNumber }
$prArguments += @("--json", "number,state,isDraft,baseRefName,baseRefOid,headRefName,headRefOid,mergeStateStatus,statusCheckRollup,changedFiles,files,url")
$pr = Invoke-CheckedGh -Arguments $prArguments | ConvertFrom-Json
if ($pr.state -ne "OPEN") { throw "PR #$($pr.number) must be OPEN for delivery audit; state=$($pr.state)." }
if ($pr.baseRefName -ne "main") { throw "PR base '$($pr.baseRefName)' must be 'main'." }
if ($pr.baseRefOid -ne (@(Invoke-CheckedGit -Path $root -Arguments @("rev-parse", "origin/main")))[0].Trim()) {
    throw "PR base changed since fetch. Recheck origin/main before auditing."
}
if ($pr.headRefName -ne $branch) { throw "PR head '$($pr.headRefName)' does not match current branch '$branch'." }
if ($pr.headRefOid -ne $head) { throw "PR head SHA '$($pr.headRefOid)' does not match local/remote HEAD '$head'." }

$repoName = (Invoke-CheckedGh -Arguments @("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")).Trim()
$paths = @($pr.files | ForEach-Object { $_.path })
if ($paths.Count -ne $pr.changedFiles) {
    # gh pr view 可能只返回前 100 个文件。逐行 JSON 编码保留路径中的特殊字符。
    $rawPaths = Invoke-CheckedGh -Arguments @("api", "repos/$repoName/pulls/$($pr.number)/files?per_page=100",
        "--paginate", "--jq", ".[] | .filename | @json")
    $paths = @($rawPaths -split "\r?\n" | Where-Object { $_ } | ForEach-Object { $_ | ConvertFrom-Json })
}
$uniquePaths = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)
foreach ($path in $paths) { [void]$uniquePaths.Add($path) }
if ($paths.Count -ne $pr.changedFiles -or $uniquePaths.Count -ne $pr.changedFiles) {
    throw "PR file list incomplete or duplicated. Expected $($pr.changedFiles), got $($uniquePaths.Count) unique paths."
}
$outOfScope = @($paths | Where-Object { -not (Test-PathInScope -Path $_ -Scope $scope) })
if ($outOfScope.Count -gt 0) {
    throw "PR contains file(s) outside declared worktree scope: $($outOfScope -join ', ')"
}

$repository = Invoke-CheckedGh -Arguments @("api", "repos/$repoName") | ConvertFrom-Json
if ($repository.default_branch -ne "main") { throw "Repository default branch must be main." }
if (-not $repository.allow_squash_merge -or $repository.allow_merge_commit -or $repository.allow_rebase_merge) {
    throw "Repository must allow squash merge only."
}
if (-not $repository.delete_branch_on_merge) { throw "Repository must delete task branches after merge." }

# 规则集和传统分支保护可以同时生效。查询失败时停止审计，新增但尚未上报的作业也必须检查。
$rules = Invoke-CheckedGh -Arguments @("api", "repos/$repoName/rules/branches/main", "--paginate",
    "--jq", '.[] | select(.type == "required_status_checks") | .parameters.required_status_checks[].context')
$classic = Invoke-CheckedGh -Arguments @("api", "repos/$repoName/branches/main",
    "--jq", '.protection.required_status_checks.contexts[]?')
$required = @((@($rules) + @($classic)) -split "\r?\n" | Where-Object { $_ })
# main 在 #649 退役了独立交付工作流。若基线或本次提交仍有该文件，继续要求其回执。
$deliveryWorkflow = ".github/workflows/ai-delivery-policy.yml"
$deliveryFiles = @(foreach ($revision in @("origin/main", $head)) {
    Invoke-CheckedGit -Path $root -Arguments @("ls-tree", "--name-only", $revision, "--", $deliveryWorkflow)
})
$checkResults = @(Get-PrStatusChecks -Rollup $pr.statusCheckRollup -RequiredContexts $required `
    -HasDeliveryWorkflow:($deliveryFiles.Count -gt 0) -RequireSuccessfulChecks:$RequireSuccessfulChecks)

$result = [pscustomobject]@{
    PullRequest = [int]$pr.number
    Url = [string]$pr.url
    Workflow = [string]$verification.Workflow
    Executor = [string]$verification.Executor
    StartConfirmation = [string]$verification.StartConfirmation
    CompletionConfirmation = [string]$verification.CompletionConfirmation
    Branch = $branch
    Base = [string]$pr.baseRefName
    Head = $head
    FilesChecked = $paths.Count
    Draft = [bool]$pr.isDraft
    MergeState = [string]$pr.mergeStateStatus
    Scope = $scope -join ","
    ChecksRequired = [bool]$RequireSuccessfulChecks
    Checks = $checkResults
}

$result | Format-List PullRequest,Url,Workflow,Executor,StartConfirmation,CompletionConfirmation,Branch,Base,Head,FilesChecked,Draft,MergeState,Scope,ChecksRequired
$checkResults | Format-Table -AutoSize
$result

