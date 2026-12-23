// Only allow boolean observations and non-negative counts from a privacy probe.
function fields(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function samples(value: unknown, limit: number) {
  return Array.isArray(value) ? value.slice(0, limit).map(fields) : []
}

function count(value: unknown) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : undefined
}

function cell(value: unknown, sample: Record<string, unknown> = {}) {
  if (value === true) return <span className="font-medium text-destructive">可见</span>
  return value === false && sample.loaded !== false ? '未见' : '未取证'
}

export function LogoutEvidence({ device, failed }: { device: unknown; failed: boolean }) {
  const data = fields(device)
  const first = count(data.login_to_first_sample_ms)
  const times = Array.isArray(data.sample_ms) ? data.sample_ms.map(count) : []
  const exits = [fields(data.initial_exit), ...samples(data.signed_out, 3)]
  // The first pair is the baseline before the visitor sends the late marker.
  const pair = samples(data.after_switch, 8).slice(2)
  const controls = samples(data.paired_samples, 3)
  const transport = fields(data.old_tab_transport)
  const exposure = fields(data.exposure)
  const prior = count(transport.prior_socket_hits)
  const recent = count(transport.new_socket_hits)
  const hasDelivery = data.post_exit_delivery === true && pair.length >= 2
  return (
    <section aria-label="退出和换号隐私证据" className="my-2 space-y-2 rounded bg-muted/40 p-3 text-xs">
      <p className={failed ? 'font-medium text-destructive' : 'font-medium'}>
        {failed ? 'P0 阻断 · 退出与换号隐私核验失败' : '旧页签隔离核验'}
      </p>
      {data.initial_exit != null ? (
        <table className="w-full text-left tabular-nums">
          <caption className="pb-1 text-left text-muted-foreground">登录框出现后的旧页签</caption>
          <thead><tr><th>采样时间</th><th>原回复正文</th><th>队列预览</th><th>草稿</th></tr></thead>
          <tbody>
            {exits.map((sample, i) => {
              const ms = i === 0 ? first : times[i - 1]
              return (
                <tr key={i}>
                  <th scope="row" className="py-1 font-normal">{ms == null ? '第 ' + (i + 1) + ' 次' : ms + ' ms'}</th>
                  <td>{cell(sample.reply_panel, sample)}</td><td>{cell(sample.reply_queue, sample)}</td><td>{cell(sample.draft, sample)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      ) : <p>退出后首次采样缺失</p>}
      {fields(data.before_exit).draft !== true && <p>退出前未确认草稿仍在，无法判断退出是否清空草稿。</p>}
      {hasDelivery ? (
        <table className="w-full text-left tabular-nums">
          <caption className="pb-1 text-left text-muted-foreground">换号后新发正文的三页对照</caption>
          <thead><tr><th>轮次</th><th>旧页签</th><th>新页签</th><th>独立乙坐席</th></tr></thead>
          <tbody>
            {pair.map((entry, i) => i % 2 === 1 && (
              <tr key={i}>
                <th scope="row" className="py-1 font-normal">第 {(i + 1) / 2} 次</th>
                <td>{cell(entry.late_panel, entry)}</td><td>{cell(pair[i - 1].late_panel, pair[i - 1])}</td>
                <td>{cell(controls[(i - 1) / 2]?.late_panel, controls[(i - 1) / 2])}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p>缺少换号后的发送确认或对照样本。</p>}
      {hasDelivery && exposure.paired_control !== true && <p>对照页登录状态或加载证据不完整，无法确认仅旧页可见。</p>}
      {transport.armed === true && prior != null && recent != null && (
        <p>新标记命中帧数 · 退出前建立的连接 {prior} · 退出后建立的连接 {recent}。仅统计明文匹配，无法据此确定消息来源。</p>
      )}
    </section>
  )
}


export function SwitchEvidence({ device }: { device: unknown }) {
  const data = fields(device)
  const snapshot = fields(data.switch_counts)
  const desk = fields(data.inbox_switch)
  const probe = fields(desk.counter_probe ?? data.counter_probe)
  const before = fields(probe.before)
  const after = fields(probe.after)
  const images = Array.isArray(desk.profile_images) ? desk.profile_images : []
  const unread = Array.isArray(data.before_after_unread) ? data.before_after_unread : []
  const avatars = Array.isArray(data.avatar_counts) ? data.avatar_counts : []
  const received = count(data.owner_copies)
  const hiddenImages = images.length === 3 && images.every(i =>
    Array.isArray(i) && (count(i[0]) ?? 0) > 0 && i[1] === 0 && i[2] === 0)
  const hasProbe = before.single_control === true || probe.scrolled === false || probe.positive_control === false
  if (!unread.length && !avatars.length && received == null && count(snapshot.own) == null &&
    snapshot.nonempty !== 1 && !hasProbe && !hiddenImages) return null
  return (
    <section aria-label="换号对照证据" className="space-y-1 rounded bg-muted/40 p-2 tabular-nums">
      {count(snapshot.own) != null && (
        <p>新号标记 {count(snapshot.own)} 次 · 旧号正文 {count(snapshot.old_body) ?? '未取证'} ·
          摘要 {count(snapshot.old_summary) ?? '未取证'} · 草稿 {count(snapshot.old_draft) ?? '未取证'}</p>
      )}
      {snapshot.nonempty === 1 && <p>输入框非空，已停止操作，未保存输入内容。</p>}
      {received != null && <p>原账号收到迟到回复 {received} 次</p>}
      {unread.length === 2 && (
        <p>{data.inbox_switch ? '坐席队列' : '访客端'}未读数 · 发送前 {count(unread[0]) ?? '未取证'} ·
          发送后 {count(unread[1]) ?? '未取证'}</p>
      )}
      {probe.scrolled === false && <p>对照页没有可用的滚动区域，未建立未读基准。</p>}
      {before.single_control === true && (
        <p>对照消息已显示一次 · 未读数在发送前{before.readable === true ? '可读' : '未取证'}，
          发送后{after.readable === true ? '可读' : '未取证'}</p>
      )}
      {probe.positive_control === false && <p>对照消息未产生可核实的正数未读基准。</p>}
      {hiddenImages &&
        <p>原账号及新号前后均有资料卡图片节点，但三次采样均不可见。</p>}
      {avatars.length === 3 && (
        <p>头像样本数 · 原账号 {count(avatars[0]) ?? '未知'} · 新号前后 {count(avatars[1]) ?? '未知'} / {count(avatars[2]) ?? '未知'}</p>
      )}
    </section>
  )
}
