import { Collapse, Table } from 'antd'

function reasonGroup(reason: string): string {
  if (/^(非簇代表|未归入有效簇|一阶段全片级挂载要求簇内)/.test(reason)) return '一阶段聚类'
  if (/^(相关性|语义准确性|价值) [\d.]+ < |^没有价值方向达到/.test(reason)) return 'Judge 评分未过线'
  if (/^judge .*评分未过线/i.test(reason)) return 'Judge 评分未过线'
  if (/^(judge .*无法判断|无法判断：)/i.test(reason)) return 'Judge 无法判断'
  if (/^(judge .*未返回判决|评分漏判)/i.test(reason)) return 'Judge 缺少判决'
  if (/证据|单场支撑/.test(reason)) return '证据不足'
  if (/上限|配额/.test(reason)) return '产出配额'
  if (/相同标签|重复|同名|语义判重/.test(reason)) return '重复候选'
  if (/目录|挂载点/.test(reason)) return '目录与挂载'
  return '其他原因'
}

interface ReasonRow {
  reason: string
  count: number
}

interface ReasonGroup {
  label: string
  count: number
  rows: ReasonRow[]
}

export default function OpenDropReasons({ reasons }: { reasons: ReasonRow[] }) {
  if (reasons.length === 0) return null
  const groups = new Map<string, ReasonGroup>()
  for (const row of reasons) {
    const label = reasonGroup(row.reason)
    const group = groups.get(label) ?? { label, count: 0, rows: [] }
    group.count += row.count
    group.rows.push(row)
    groups.set(label, group)
  }
  const sorted = [...groups.values()].sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
  const total = sorted.reduce((sum, group) => sum + group.count, 0)

  return (
    <Collapse
      size="small"
      items={[
        {
          key: 'reasons',
          label: `淘汰原因（${total} 条）`,
          children: (
            <Table<ReasonGroup>
              size="small"
              rowKey="label"
              dataSource={sorted}
              pagination={false}
              columns={[
                { title: '原因分类', dataIndex: 'label' },
                { title: '数量', dataIndex: 'count', width: 96, align: 'right' },
              ]}
              expandable={{
                expandedRowRender: ({ rows }) => (
                  <Table<ReasonRow>
                    size="small"
                    rowKey="reason"
                    dataSource={[...rows].sort(
                      (a, b) => b.count - a.count || a.reason.localeCompare(b.reason),
                    )}
                    columns={[
                      { title: '具体原因', dataIndex: 'reason' },
                      { title: '数量', dataIndex: 'count', width: 80, align: 'right' },
                    ]}
                    pagination={rows.length > 8 ? { pageSize: 8, showSizeChanger: false } : false}
                  />
                ),
              }}
            />
          ),
        },
      ]}
    />
  )
}
