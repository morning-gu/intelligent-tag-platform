import { Space, Tag } from 'antd'
import type { CandidateSource } from '../api/candidateProvenance'

const sources: Record<CandidateSource, [string, string]> = {
  stage1: ['一阶段', 'cyan'],
  stage2: ['二阶段', 'blue'],
  character: ['角色生成', 'magenta'],
  web_derived: ['衍生梗', 'purple'],
  web_generic: ['通用热梗', 'gold'],
}

export default function CandidateSourceTags({ sources: values }: { sources: CandidateSource[] }) {
  return (
    <Space wrap size={4}>
      {values.map(
        (key) =>
          sources[key] && (
            <Tag key={key} color={sources[key][1]}>
              {sources[key][0]}
            </Tag>
          ),
      )}
    </Space>
  )
}
