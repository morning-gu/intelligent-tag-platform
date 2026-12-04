import { Col, Form, InputNumber, Row, Switch, Typography } from 'antd'
import { useEffect, useState } from 'react'
import { fetchOpenGenerationBatchDefaults, type OpenGenerationBatch, type OpenGenerationDefaults } from '../api/openGenerationBatch'

export interface OpenGenerationBatchDraft {
  scenes?: number | null
  directories?: number | null
}

export function useOpenGenerationBatchDefaults(enabled = true) {
  const [defaults, setDefaults] = useState<OpenGenerationDefaults>()
  const [loadFailed, setLoadFailed] = useState(false)

  useEffect(() => {
    if (!enabled) return
    let cancelled = false
    fetchOpenGenerationBatchDefaults()
      .then((result) => {
        if (cancelled) return
        setDefaults(result)
        setLoadFailed(false)
      })
      .catch(() => {
        if (cancelled) return
        setDefaults(undefined)
        setLoadFailed(true)
      })
    return () => { cancelled = true }
  }, [enabled])

  return { defaults, loadFailed }
}

export function openGenerationBatchOverride(
  draft: OpenGenerationBatchDraft | undefined,
  defaults: OpenGenerationBatch | undefined,
): OpenGenerationBatch | undefined {
  if (!defaults || (draft?.scenes == null && draft?.directories == null)) return undefined
  return {
    scenes: draft?.scenes ?? defaults.scenes,
    directories: draft?.directories ?? defaults.directories,
  }
}

const MIN_BATCH_SIZE = 1
const MAX_BATCH_SIZE = 16
const BATCH_FIELDS = [
  { key: 'scenes', label: '每批场景数（j）' },
  { key: 'directories', label: '每批目录数（k）' },
] as const

export default function OpenGenerationBatchFields({
  defaults, loadFailed,
}: {
  defaults?: OpenGenerationDefaults
  loadFailed: boolean
}) {
  return (
    <>
      <Row gutter={16}>
        {BATCH_FIELDS.map(({ key, label }) => (
          <Col xs={24} sm={12} key={key}>
            <Form.Item
              name={['generation_batch', key]}
              label={label}
              preserve={false}
              rules={[{
                type: 'integer', min: MIN_BATCH_SIZE, max: MAX_BATCH_SIZE,
                message: '请输入 1 到 16 的整数',
              }]}
            >
              <InputNumber
                min={MIN_BATCH_SIZE}
                max={MAX_BATCH_SIZE}
                disabled={!defaults}
                placeholder={defaults ? `默认 ${defaults[key]}` : undefined}
                style={{ width: '100%' }}
              />
            </Form.Item>
          </Col>
        ))}
      </Row>
      <Form.Item
        name="web_memes_enabled"
        label="开启网络热梗搜索"
        preserve={false}
        getValueProps={(value: boolean | undefined) => ({ checked: value ?? defaults?.web_memes_enabled })}
      >
        <Switch aria-label="开启网络热梗搜索" disabled={defaults?.web_memes_enabled == null} />
      </Form.Item>
      {loadFailed && (
        <Typography.Text type="secondary">读取开放生成默认配置失败，本次将使用服务配置。</Typography.Text>
      )}
    </>
  )
}
