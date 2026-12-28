import { useState } from 'react'
import { GlassButton } from '../primitives'

export type Step1Field =
  | 'projectName'
  | 'packSlugInput'
  | 'versionCode'
  | 'pcUrl'
  | 'h5Url'
  | 'apiUrl'
  | 'adminUrl'
  | 'prodUrl'
  | 'accountSlots'

interface Props {
  projectName: string
  packSlugInput: string
  versionCode: string
  pcUrl: string
  h5Url: string
  apiUrl: string
  adminUrl: string
  prodUrl: string
  accountSlots: string
  isPrefilled: boolean
  onChange: (field: Step1Field, value: string) => void
  onResetBlank: () => void
  onNext: () => void
}

export function OnboardingStep1Config({
  projectName,
  packSlugInput,
  versionCode,
  pcUrl,
  h5Url,
  apiUrl,
  adminUrl,
  prodUrl,
  accountSlots,
  isPrefilled,
  onChange,
  onResetBlank,
  onNext,
}: Props) {
  const [error, setError] = useState('')

  const handleNext = () => {
    if (!projectName.trim()) {
      setError('请填写项目名称')
      return
    }
    const cleanPc = pcUrl.trim()
    if (!cleanPc || !/^https?:\/\/.+/i.test(cleanPc)) {
      setError('请填写有效的 Web PC 测试地址（须以 http:// 或 https:// 开头）')
      return
    }
    setError('')
    onNext()
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className="block space-y-1">
          <span className="font-medium">项目名称 <span style={{ color: 'var(--lg-danger)' }}>*</span></span>
          <input aria-label="项目名称" placeholder="如：会员电商中台" value={projectName} onChange={(e) => { onChange('projectName', e.target.value); setError('') }} className="glass-sub w-full rounded-xl px-3 py-2" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">配置包标识（英文 Slug，可选）</span>
          <input aria-label="配置包标识" placeholder="如：member-portal（留空自动生成）" value={packSlugInput} onChange={(e) => onChange('packSlugInput', e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">首个待测版本</span>
          <input aria-label="首个待测版本" placeholder="如：v17.0.0" value={versionCode} onChange={(e) => onChange('versionCode', e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">Web PC 测试地址 <span style={{ color: 'var(--lg-danger)' }}>*</span></span>
          <input aria-label="Web PC 测试地址" placeholder="https://staging.example.org" value={pcUrl} onChange={(e) => { onChange('pcUrl', e.target.value); setError('') }} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">H5 / 移动端地址（可选）</span>
          <input aria-label="H5 移动端地址" placeholder="https://m-staging.example.org" value={h5Url} onChange={(e) => onChange('h5Url', e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">API Base URL（可选）</span>
          <input aria-label="API Base URL" placeholder="https://api-staging.example.org" value={apiUrl} onChange={(e) => onChange('apiUrl', e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">运营后台 Admin URL（可选）</span>
          <input aria-label="运营后台地址" placeholder="https://admin-staging.example.org" value={adminUrl} onChange={(e) => onChange('adminUrl', e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" />
        </label>
        <label className="block space-y-1">
          <span className="font-medium">生产地址（默认严格只读锁，可选）</span>
          <input aria-label="生产地址" placeholder="https://www.example.org" value={prodUrl} onChange={(e) => onChange('prodUrl', e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" />
        </label>
        <label className="block space-y-1 sm:col-span-2">
          <span className="font-medium">测试账号凭证槽位（环境变量句柄）</span>
          <input aria-label="测试账号凭证槽位" value={accountSlots} onChange={(e) => onChange('accountSlots', e.target.value)} className="glass-sub w-full rounded-xl px-3 py-2 font-mono" />
        </label>
      </div>
      {error && (
        <div role="alert" className="rounded-xl px-3 py-2 text-xs font-medium" style={{ background: 'var(--lg-danger-soft)', color: 'var(--lg-danger)' }}>
          {error}
        </div>
      )}
      <div className="flex items-center justify-between gap-2">
        <div>
          {isPrefilled && <GlassButton size="sm" onClick={() => { onResetBlank(); setError('') }}>清空新建</GlassButton>}
        </div>
        <GlassButton variant="primary" onClick={handleNext}>下一步：自动勘探 / 导入资料</GlassButton>
      </div>
    </div>
  )
}
