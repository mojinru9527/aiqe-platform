#requires -Version 5.1
<#
release.ps1 — 腾讯云一键发布（自动化：build → digest → 提交 → 上传 → 发布）

用法（仓库根目录执行）:
  # 全流程（构建+提取digest+提交登记+上传+验证+发布+确认上线）
  pwsh scripts/ops/release.ps1 -Tag release-20260823-0003 -Publish

  # 只构建+提交登记（不发布，线下检查后网页点发布）
  pwsh scripts/ops/release.ps1 -Tag release-20260823-0003

  # 只回滚
  pwsh scripts/ops/release.ps1 rollback -Tag main

  # 只备份
  pwsh scripts/ops/release.ps1 backup

参数:
  -Tag        镜像 tag（release- 前缀；rollback 时填目标镜像如 main）
  -Publish    构建提交流程后立即发布（默认不发布）
  -Token      release-console 令牌（首次输入后保存到 ~\.cameltv-release-console\token.json）
  -BaseUrl    release-console API（默认 https://release.platform.example.com）
  -Host       服务器地址（默认 111.230.155.116）
  -User       SSH 用户（默认 root）
  -KeyPath    SSH 密钥（默认 ./release-platform-key 或 ~/.ssh/cameltv_tencent_lighthouse）
  -IcpNumber  备案号
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("release", "rollback", "backup")]
    [string]$Command = "release",
    [string]$Tag = "",
    [switch]$Publish,
    [string]$Token = "",
    [string]$BaseUrl = "https://release.platform.example.com",
    [string]$HostName = "111.230.155.116",
    [string]$UserName = "root",
    [string]$KeyPath = "",
    [string]$IcpNumber = "粤ICP备2026121122号-1",
    [string]$OutputDir = "F:\CamelTv-safe-backup\release-artifacts",
    [string]$ReleaseDir = "/opt/cameltv-release",
    [ValidateSet('combined', 'split')]
    [string]$RuntimeMode = 'combined',
    [string]$ExecutionConfig = '',
    [switch]$DryRun,
    # C252-2：上传前回收历史发布 tar（镜像保留，回滚锚点不依赖 tar）
    [switch]$ReclaimPrevious
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot 'capacity.ps1')
. (Join-Path $PSScriptRoot 'release-build.ps1')
. (Join-Path $PSScriptRoot 'release-transfer.ps1')
. (Join-Path $PSScriptRoot 'release-reconcile.ps1')

# ── Token 管理（首次输入，之后存本地）─────────────────────────────
$tokenStore = "$HOME\.cameltv-release-console\token.json"
if (-not $Token -and (Test-Path $tokenStore)) {
    $Token = (Get-Content $tokenStore -Raw | ConvertFrom-Json).token
}
if ($Command -ne "backup" -and -not $Token) {
    $Token = Read-Host "请输入 RELEASE_CONSOLE_TOKEN（回车保存到本地，之后免输入）"
    New-Item -ItemType Directory -Force -Path (Split-Path $tokenStore) | Out-Null
    @{ token = $Token } | ConvertTo-Json | Set-Content $tokenStore -Encoding UTF8
}

# ── SSH 密钥（发布密钥优先）──────────────────────────────────────
if (-not $KeyPath) {
    $candidates = @("F:\CamelTv-safe-backup\release-platform-key", "$HOME\.ssh\cameltv_tencent_lighthouse")
    $KeyPath = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}

# ── 辅助 ────────────────────────────────────────────────────────
function Invoke-Api([string]$method, [string]$path, $body = $null) {
    # C252-1：记录最后一次请求级错误，供"请求中断但服务端已完成"的核对使用
    $script:LastApiError = ''
    $headers = @{ Authorization = "Bearer $Token"; "Content-Type" = "application/json" }
    $params = @{ Uri = "$BaseUrl$path"; Method = $method; Headers = $headers; UseBasicParsing = $true; TimeoutSec = 900 }
    if ($body) { $params.Body = ($body | ConvertTo-Json -Depth 6) }
    try {
        $r = Invoke-RestMethod @params
        if ($r.code -ne 0 -and $r.code -ne $null) { Write-Host "API 异常: $($r.msg)" -ForegroundColor Red; return $null }
        return $r
    } catch {
        $script:LastApiError = $_.Exception.Message
        Write-Host "API 失败: $($_.Exception.Message)" -ForegroundColor Red
        return $null
    }
}

function Invoke-BuildxExport {
    # 通过 cmd /c 把「完整 argv」原样透传给 docker buildx。
    #
    # 背景：PowerShell 5.1 脚本模式（pwsh -File / pwsh script.ps1）对含「冒号/反斜杠」的
    # 原生参数会做二次引号包裹（native argument re-quoting），导致 buildx 解析
    # --output=type=docker,dest=... 时报：
    #   ERROR: parse error on line 1, column 18: bare " in non-quoted-field
    # 并以非零退出码失败（2026-08-29 批量 206 发布实践实测；同命令交互式 -Command 却正常）。
    # cmd /c 不会重新引号，argv 原样透传，无论交互式/脚本模式都能稳定导出。
    param(
        [string]$Cwd,
        [string]$Image,
        [string]$Dockerfile,
        [string]$BuildArg,
        [string]$Target,
        [string]$Dest
    )
    Push-Location $Cwd
    try {
        # C248-8：BuildKit 默认网络在本机取 deb.debian.org 个别 .deb 会稳定失败
        # （2026-09-17 两次复现：`Failed to fetch … liberror-perl … Unable to connect`），
        # 表现为 runner target 构建中断、进而"看起来"只能复用旧镜像。构建期不需要网络隔离，
        # 用 host 网络实测可完整构建 4 个镜像，故固定 --network=host。
        $cmd = "docker buildx build --builder desktop-linux --network=host -t `"$Image`""
        if ($Dockerfile) { $cmd += " -f `"$Dockerfile`"" }
        if ($BuildArg)   { $cmd += " --build-arg `"$BuildArg`"" }
        if ($Target)     { $cmd += " --target `"$Target`"" }
        $metadataPath = "$Dest.metadata.json"
        if (Test-Path -LiteralPath $metadataPath) { Remove-Item -LiteralPath $metadataPath }
        $cmd += " --metadata-file `"$metadataPath`" --output=type=docker,dest=`"$Dest`" ."
        Write-Host "  buildx export: $cmd" -ForegroundColor DarkGray
        cmd /c $cmd 2>&1 | Select-Object -Last 2
        if ($LASTEXITCODE -ne 0) { throw "buildx 导出失败: $cmd" }
    } finally { Pop-Location }
}

# ── 发布流程 ────────────────────────────────────────────────────
function Get-AlembicHead([string]$RepoRoot) {
    # Batch 249（ADR-0015 §4）：发布 manifest 必须携带真实 alembic revision。
    # `alembic heads` 是离线命令（只读 versions 目录），不需要数据库连接。
    $backend = Join-Path $RepoRoot 'test-platform-v2\backend'
    $py = Join-Path $backend '.venv\Scripts\python.exe'
    if (-not (Test-Path $py)) { $py = 'python' }
    Push-Location $backend
    try {
        $output = & $py -m alembic heads 2>&1 | Out-String
    } finally {
        Pop-Location
    }
    $heads = @($output -split "`r?`n" |
        Where-Object { $_ -match '\(head\)' } |
        ForEach-Object { ($_.Trim() -split '\s+')[0] } |
        Where-Object { $_ } |
        Select-Object -Unique)
    if ($heads.Count -ne 1) {
        throw "alembic heads 必须恰好一个（实际: $($heads -join ', ')）—— 请先解决多分支 head 再发布"
    }
    return $heads[0]
}

function Invoke-Release {
    if (-not $Tag) { throw "-Tag 必填（如 release-20260823-0003）" }
    if ($Tag -notmatch '^release-\d{8}-\d{4}$') { throw 'Use an immutable release-YYYYMMDD-NNNN tag' }
    # 平台简化批次：只有一套部署拓扑，compose 钉扎对两种 runtime_mode 都必需。
    if (-not $ExecutionConfig -or -not (Test-Path -LiteralPath $ExecutionConfig -PathType Leaf)) {
        throw 'Release requires a reviewed deploy Compose configuration (-ExecutionConfig)'
    }
    $gitSha = (git -C $repoRoot rev-parse HEAD).Trim()
    Write-Host "==> Git SHA: $gitSha" -ForegroundColor Cyan
    $alembicHead = Get-AlembicHead -RepoRoot $repoRoot
    Write-Host "==> Alembic head: $alembicHead" -ForegroundColor Cyan

    # ── DryRun（C249-1）：只计算 manifest/digest 预览，不构建 / 不登记 / 不上传 / 不发布 ──
    # 背景：QA 曾用真实脚本"实测"某个函数，误触完整发布构建流程。
    if ($DryRun) {
        if (-not $ExecutionConfig -or -not (Test-Path -LiteralPath $ExecutionConfig -PathType Leaf)) {
            throw 'DryRun 仍需 -ExecutionConfig 以计算 execution_config_sha256'
        }
        $zero64 = "0" * 64
        $preview = [ordered]@{
            schema_version = '1.0'; release_id = ($Tag -replace '[^a-z0-9-]', '-'); git_sha = $gitSha
            runtime_mode = $RuntimeMode
            database = @{ alembic_heads = @($alembicHead); target_revision = $alembicHead; rollback_mode = 'application-rollback-or-forward-fix' }
            frontend = @{ image = 'cameltv-tp-frontend'; digest = '<computed during build>'; sbom_sha256 = $zero64 }
            backend = @{ image = 'cameltv-tp-backend'; digest = '<computed during build>'; sbom_sha256 = $zero64; openapi_sha256 = $zero64 }
            runner = @{ image = 'cameltv-tp-runner'; digest = '<computed during build>'; sbom_sha256 = $zero64 }
            execution_config_sha256 = (Get-FileHash -LiteralPath $ExecutionConfig -Algorithm SHA256).Hash.ToLowerInvariant()
        }
        New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
        $previewPath = Join-Path $OutputDir "$Tag-dryrun-manifest.json"
        [IO.File]::WriteAllText($previewPath, ($preview | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
        Write-Host "==> DryRun：未构建、未登记、未上传、未发布" -ForegroundColor Yellow
        Write-Host "==> manifest 预览已写入 $previewPath" -ForegroundColor Green
        $preview | ConvertTo-Json -Depth 6
        return
    }

    # 1. 构建镜像（buildx export 会构建，无需先 docker build 一次）
    Write-Host "==> 导出前端 cameltv-tp-frontend:$Tag (ICP=$IcpNumber)" -ForegroundColor Cyan
    Write-Host "==> 导出后端 cameltv-tp-backend:$Tag" -ForegroundColor Cyan

    # Export first: type=docker does not load the new tag into the local store.
    # Metadata binds the manifest to this build, even on a first clean release.
    # 平台简化批次：部署面只有一套拓扑（backend(api) + frontend + runner），
    # 因此三件制品与 compose 钉扎不再区分 runtime_mode，恒定为发布内容。
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
    Invoke-BuildxExport -Cwd $repoRoot -Image "cameltv-tp-backend:$Tag" -Dockerfile "test-platform-v2/backend/Dockerfile" -Target api -Dest "$OutputDir\$Tag-backend.tar"
    Invoke-BuildxExport -Cwd "$repoRoot\test-platform-v2\frontend" -Image "cameltv-tp-frontend:$Tag" -BuildArg "VITE_ICP_NUMBER=$IcpNumber" -Dest "$OutputDir\$Tag-frontend.tar"
    $feDigest = Get-ExportDigest "$OutputDir\$Tag-frontend.tar.metadata.json"
    $beDigest = Get-ExportDigest "$OutputDir\$Tag-backend.tar.metadata.json"
    $archives = @("$OutputDir\$Tag-backend.tar", "$OutputDir\$Tag-frontend.tar")
    Invoke-BuildxExport -Cwd $repoRoot -Image "cameltv-tp-runner:$Tag" -Dockerfile "test-platform-v2/backend/Dockerfile" -Target runner -Dest "$OutputDir\$Tag-runner.tar"
    $runnerDigest = Get-ExportDigest "$OutputDir\$Tag-runner.tar.metadata.json"
    $archives += "$OutputDir\$Tag-runner.tar"
    $configArtifact = "$OutputDir\$Tag-deploy.yml"
    Copy-Item -LiteralPath $ExecutionConfig -Destination $configArtifact
    $executionChecksum = (Get-FileHash -LiteralPath $configArtifact -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host "==> 前端 digest: $feDigest" -ForegroundColor Green
    Write-Host "==> 后端 digest: $beDigest" -ForegroundColor Green

    # 3. 生成 manifest + 提交登记
    $releaseId = $Tag -replace "[^a-z0-9-]", "-"
    $zero64 = "0" * 64
    $manifest = @{
        schema_version = "1.0"
        release_id = $releaseId
        git_sha = $gitSha
        frontend = @{ image = "cameltv-tp-frontend"; digest = "sha256:$feDigest"; sbom_sha256 = $zero64 }
        backend = @{ image = "cameltv-tp-backend"; digest = "sha256:$beDigest"; sbom_sha256 = $zero64; openapi_sha256 = $zero64 }
        database = @{ alembic_heads = @($alembicHead); target_revision = $alembicHead; rollback_mode = "application-rollback-or-forward-fix" }
        config_schema = "platform-runtime/v1"
        secret_refs = @("secret://production/cameltv/platform@v1")
        qa_evidence = @("artifact://release-platform/qa-e2e")
    }
    $manifest.runtime_mode = $RuntimeMode
    $manifest.runner = @{ image = 'cameltv-tp-runner'; digest = "sha256:$runnerDigest"; sbom_sha256 = $zero64 }
    $manifest.execution_config_sha256 = $executionChecksum
    $manifest = $manifest | ConvertTo-Json -Depth 6
    [IO.File]::WriteAllText("$OutputDir\$Tag-manifest.json", $manifest, [Text.UTF8Encoding]::new($false))

    Write-Host "==> 提交登记 $releaseId" -ForegroundColor Cyan
    $submit = Invoke-Api "POST" "/api/deployments" @{
        release_id = $releaseId; image_tag = $Tag; manifest_json = $manifest
    }
    if (-not $submit -or -not $submit.deployment_id) { throw "提交登记失败" }
    $deploymentId = $submit.deployment_id
    Write-Host "==> 登记成功 id=$deploymentId（状态 DRAFT）" -ForegroundColor Green

    # 4. Upload the archives produced above.
    Write-Host "==> 上传镜像" -ForegroundColor Cyan
    ssh -i $KeyPath -o BatchMode=yes "${UserName}@${HostName}" "mkdir -p $ReleaseDir" 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Cannot prepare remote release directory' }
    if ($ReclaimPrevious) {
        # C252-2：上传前回收历史发布 tar（镜像仍在服务器，回滚锚点不依赖 tar）。
        # 依据 2026-09-17 实测：上传后磁盘一度 94%（2.7G 可用），需按发布节奏回收。
        Write-Host "==> 回收历史发布 tar（保留镜像与本次 $Tag 的 tar）" -ForegroundColor Cyan
        $reclaim = "echo 'before:'; df -h / | tail -1; " +
            "ls -1 $ReleaseDir/release-*.tar 2>/dev/null | grep -v '$Tag-' > /tmp/reclaim.list || true; " +
            "if [ -s /tmp/reclaim.list ]; then xargs -r rm -f < /tmp/reclaim.list; fi; " +
            "echo removed_tars:; wc -l < /tmp/reclaim.list; echo 'after:'; df -h / | tail -1"
        ssh -i $KeyPath -o BatchMode=yes "${UserName}@${HostName}" $reclaim
    }
    Assert-ReleaseUploadCapacity -HostName $HostName -UserName $UserName -KeyPath $KeyPath `
        -ReleaseDir $ReleaseDir -Archives $archives
    # 并行上传发布制品（独立文件无冲突；单连接带宽受限，并行可缩短总时长）
    $transferScript = Join-Path $PSScriptRoot 'release-transfer.ps1'
    $upload = {
        param($script, $key, $source, $destination)
        . $script
        Send-ReleaseArchive -KeyPath $key -Source $source -Destination $destination
    }
    $artifacts = @($archives) + @($configArtifact)
    $upJobs = @(foreach ($artifact in $artifacts) {
        Start-Job -ScriptBlock $upload -ArgumentList $transferScript, $KeyPath, $artifact, "${UserName}@${HostName}:$ReleaseDir/"
    })
    Wait-ReleaseUploads -Jobs $upJobs

    # 5. 发布（可选）
    if ($Publish) {
        Write-Host "==> 验证 manifest $deploymentId" -ForegroundColor Cyan
        $val = Invoke-Api "POST" "/api/deployments/$deploymentId/validate" $null
        if (-not $val) { throw "验证失败（manifest 校验未通过，请到网页检查）" }
        Write-Host "==> 发布 $deploymentId" -ForegroundColor Cyan
        $pub = Invoke-Api "POST" "/api/deployments/$deploymentId/publish" @{ image_tag = $Tag }
        $stateAfterPublish = ''
        if ($pub) {
            $stateAfterPublish = 'PROD_OBSERVING'
            Write-Host "==> 发布成功: $($pub.summary)" -ForegroundColor Green
        } else {
            # C252-1：请求可能在客户端侧中断，而服务端已经执行完；先核对真实状态再下结论
            Write-Host "==> 发布请求未返回（$($script:LastApiError)），正在核对服务端真实状态…" -ForegroundColor Yellow
            $outcome = Resolve-DeploymentOutcome -DeploymentId $deploymentId -QueryState {
                param($id)
                (Invoke-Api "GET" "/api/deployments/$id").state
            }
            if (-not $outcome.Succeeded) { throw "发布失败：$($outcome.Reason)" }
            $stateAfterPublish = $outcome.State
            Write-Host "==> 服务端已完成（状态 $stateAfterPublish）：请求中断 ≠ 发布失败，请勿重发" -ForegroundColor Green
        }
        if ($stateAfterPublish -eq 'PROD_OBSERVING') {
            Write-Host "==> 确认上线（线上健康检查）" -ForegroundColor Cyan
            $ver = Invoke-Api "POST" "/api/deployments/$deploymentId/verify" $null
            if ($ver) { Write-Host "==> 上线确认: $($ver.summary)" -ForegroundColor Green }
            else { Write-Host "==> 上线确认未通过，请到网页 https://release.platform.example.com 手动「确认上线」" -ForegroundColor Yellow }
        } else {
            Write-Host "==> 已处于 $stateAfterPublish，跳过「确认上线」" -ForegroundColor Green
        }
    } else {
        Write-Host "==> 构建+提交完成。去网页 https://release.platform.example.com 点「发布」即可（状态 VALIDATED 后）" -ForegroundColor Yellow
    }
}

function Invoke-Rollback {
    if (-not $Tag) { throw "rollback 需 -Tag（目标镜像如 main）" }
    $list = Invoke-Api "GET" "/api/deployments"
    if (-not $list) { return }
    $deploy = @($list) | Select-Object -First 1
    if (-not $deploy) { Write-Host "无发布记录" -ForegroundColor Yellow; return }
    $rb = Invoke-Api "POST" "/api/deployments/$($deploy.id)/rollback" @{ image_tag = $Tag }
    if ($rb) { Write-Host "==> 回滚成功: $($rb.summary)" -ForegroundColor Green; return }
    # C252-1：回滚请求同样可能中断在客户端；按状态核对（PROD_ROLLED_BACK 视为成功）
    Write-Host "==> 回滚请求未返回（$($script:LastApiError)），正在核对服务端真实状态…" -ForegroundColor Yellow
    $outcome = Resolve-DeploymentOutcome -DeploymentId $deploy.id -QueryState {
        param($id)
        (Invoke-Api "GET" "/api/deployments/$id").state
    } -SuccessStates @('PROD_ROLLED_BACK') -FailureStates @('PROD_FAILED')
    if ($outcome.Succeeded) {
        Write-Host "==> 服务端已回滚完成（状态 $($outcome.State)）：请求中断 ≠ 回滚失败" -ForegroundColor Green
    } else {
        throw "回滚失败：$($outcome.Reason)"
    }
}

function Invoke-Backup {
    $list = Invoke-Api "GET" "/api/deployments"
    if (-not $list) { return }
    $deploy = @($list) | Select-Object -First 1
    if (-not $deploy) {
        Write-Host "无发布记录，无法备份（需先发布）" -ForegroundColor Yellow
        return
    }
    $bk = Invoke-Api "POST" "/api/deployments/$($deploy.id)/backup" $null
    if ($bk) { Write-Host "==> 备份成功: $($bk.summary)" -ForegroundColor Green }
}

switch ($Command) {
    "release" { Invoke-Release }
    "rollback" { Invoke-Rollback }
    "backup" { Invoke-Backup }
}

