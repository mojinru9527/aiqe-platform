import api, { cachedGet, clearApiCache } from './client'
import type { Environment, EnvironmentVariable } from '@/types'

const BASE = '/environments'

// ── Environment CRUD ──

export async function fetchEnvironments(signal?: AbortSignal): Promise<Environment[]> {
  // Batch 176（FIX-173-P1-02）：传 signal 也命中会话缓存（静态数据跨页共享），
  // 未命中时发起可取消请求并回写缓存。
  return cachedGet<Environment[]>(BASE, undefined, { ttl: 60_000, signal })
}

export async function createEnvironment(body: {
  name: string; env_type?: string; base_url?: string; description?: string
  prod_write_mode?: 'STRICT_READONLY' | 'CONTROLLED_CANARY'
  access_type?: string; execution_mode?: string; runner_key?: string
}): Promise<Environment> {
  clearApiCache(BASE)
  return api.post(BASE, body)
}

export async function updateEnvironment(id: number, body: {
  name?: string; env_type?: string; base_url?: string; description?: string
  prod_write_mode?: 'STRICT_READONLY' | 'CONTROLLED_CANARY'
  access_type?: string; execution_mode?: string; runner_key?: string
}): Promise<Environment> {
  clearApiCache(BASE)
  return api.put(`${BASE}/${id}`, body)
}

export async function deleteEnvironment(id: number): Promise<{ deleted: boolean }> {
  clearApiCache(BASE)
  return api.delete(`${BASE}/${id}`)
}

// ── Variable CRUD ──

export async function fetchVariables(envId: number): Promise<EnvironmentVariable[]> {
  return api.get(`${BASE}/${envId}/variables`)
}

export async function createVariable(envId: number, body: {
  key: string; value: string; encrypted?: boolean; description?: string
}): Promise<EnvironmentVariable> {
  clearApiCache(BASE)
  return api.post(`${BASE}/${envId}/variables`, body)
}

export async function updateVariable(envId: number, varId: number, body: {
  key?: string; value?: string; encrypted?: boolean; description?: string
}): Promise<EnvironmentVariable> {
  clearApiCache(BASE)
  return api.put(`${BASE}/${envId}/variables/${varId}`, body)
}

export async function deleteVariable(envId: number, varId: number): Promise<{ deleted: boolean }> {
  clearApiCache(BASE)
  return api.delete(`${BASE}/${envId}/variables/${varId}`)
}

export async function resolveVariables(environmentId: number, template: string): Promise<{ resolved: string }> {
  return api.post(`${BASE}/resolve`, { environment_id: environmentId, template })
}


