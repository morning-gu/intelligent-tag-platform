import { apiFetch } from './client'
import type { WebMemesProvider } from '../shared/labels'

export interface OpenGenerationBatch {
  scenes: number
  directories: number
}

export interface OpenGenerationDefaults extends OpenGenerationBatch {
  web_memes_enabled?: boolean
  web_memes_provider?: WebMemesProvider
}

export function fetchOpenGenerationBatchDefaults(): Promise<OpenGenerationDefaults> {
  return apiFetch('/api/v1/generation/open-batch-defaults')
}
