export type CandidateSource = 'scene' | 'film' | 'web'

const STAGE_SOURCES: Partial<Record<number, CandidateSource>> = {
  1: 'scene',
  2: 'film',
  3: 'web',
}

export function sourceFromStage(stage?: number): CandidateSource | undefined {
  return stage === undefined ? undefined : STAGE_SOURCES[stage]
}

export interface WebMeme {
  term: string
  category: 'film_derived' | 'generic'
  usage_claim: string
  evidence: { url: string; title: string; quotation: string }[]
}

export interface CandidateProvenance {
  candidate_sources?: CandidateSource[]
  web_memes?: WebMeme[]
}
