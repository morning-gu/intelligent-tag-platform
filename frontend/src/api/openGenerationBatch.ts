import { apiFetch } from './client'

export interface OpenGenerationBatch {
  scenes: number
  directories: number
}

export function fetchOpenGenerationBatchDefaults(): Promise<OpenGenerationBatch> {
  return apiFetch('/api/v1/generation/open-batch-defaults')
}
