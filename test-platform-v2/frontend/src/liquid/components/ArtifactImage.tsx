import { useEffect, useState, type ImgHTMLAttributes } from 'react'
import api from '@/api/client'
import { API_BASE_URL } from '@/api/baseUrl'
import { useAuthStore } from '@/stores/auth'

type Props = ImgHTMLAttributes<HTMLImageElement> & { src: string; alt: string }

export function ArtifactImage({ src, alt, ...props }: Props) {
  const project = useAuthStore((s) => s.currentProjectId)
  const candidate = src.startsWith(API_BASE_URL + '/') ? src.slice(API_BASE_URL.length + 1) : ''
  const path = /^qa-agent\/v2\/runs\/[^/]+\/artifacts\/[^/]+$/.test(candidate) ? candidate : ''
  const [image, setImage] = useState<{ key: string; url: string }>()
  const key = JSON.stringify([project, path])
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    let url = ''
    async function load() {
      try {
        const blob = await api.get<Blob, Blob>(path, { responseType: 'blob', signal: controller.signal })
        if (controller.signal.aborted) return
        if (blob.type.startsWith('image/')) url = URL.createObjectURL(blob)
      } catch {
        // No unauthenticated retry for a protected artifact.
      }
      if (!controller.signal.aborted) setImage({ key, url })
    }
    void load()
    return () => {
      controller.abort()
      if (url) URL.revokeObjectURL(url)
    }
  }, [path, key])
  if (!path) return <img {...props} src={src} alt={alt} referrerPolicy="no-referrer" />
  if (image?.key !== key) return <span>正在加载截图…</span>
  return image.url ? <img {...props} src={image.url} alt={alt} /> : <span>截图不可用</span>
}
