export type CandidateSource = 'stage1' | 'stage2' | 'web_derived' | 'web_generic'

export interface CandidateProvenance {
  candidate_sources?: CandidateSource[]
}
