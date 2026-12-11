import { apiFetch } from './client'

export interface OpenGenerationBatch {
  scenes: number
  directories: number
}

export type OpenGenerationModality = 'video' | 'script' | 'dialogue'

export interface OpenGenerationDefaults extends OpenGenerationBatch {
  web_memes_enabled?: boolean
  modalities?: OpenGenerationModality[] | null
}

export function fetchOpenGenerationBatchDefaults(): Promise<OpenGenerationDefaults> {
  return apiFetch('/api/v1/generation/open-batch-defaults')
}
