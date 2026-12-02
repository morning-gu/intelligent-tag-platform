export type CandidateSource = 'scene' | 'film' | 'web'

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
