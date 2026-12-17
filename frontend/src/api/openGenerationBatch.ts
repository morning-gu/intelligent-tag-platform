import { apiFetch } from './client'

export interface OpenGenerationBatch {
  scenes: number
  directories: number
  characters?: number
}

export type OpenGenerationModality = 'video' | 'script' | 'dialogue'

export interface OpenGenerationDefaults extends OpenGenerationBatch {
  characters?: number
  web_memes_enabled?: boolean
  modalities?: OpenGenerationModality[] | null
}

export function fetchOpenGenerationBatchDefaults(): Promise<OpenGenerationDefaults> {
  return apiFetch('/api/v1/generation/open-batch-defaults')
}
