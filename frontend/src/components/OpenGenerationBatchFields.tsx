import { Col, Form, InputNumber, Row, Switch, Typography } from 'antd'
import { useEffect, useState } from 'react'
import { fetchOpenGenerationBatchDefaults, type OpenGenerationBatch } from '../api/openGenerationBatch'

export interface OpenGenerationBatchDraft {
  scenes?: number | null
  directories?: number | null
}

export function useOpenGenerationBatchDefaults(enabled = true) {
  const [defaults, setDefaults] = useState<OpenGenerationBatch>()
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
    return () => {
      cancelled = true
    }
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
  defaults,
  loadFailed,
}: {
  defaults?: OpenGenerationBatch
  loadFailed: boolean
}) {
  return (
    <div className="ui-subpanel" style={{ marginBottom: 16 }}>
      <Row gutter={16} align="bottom">
        {BATCH_FIELDS.map(({ key, label }) => (
          <Col xs={24} sm={8} key={key}>
            <Form.Item
              name={['generation_batch', key]}
              label={label}
              preserve={false}
              style={{ marginBottom: 0 }}
              rules={[
                {
                  type: 'integer',
                  min: MIN_BATCH_SIZE,
                  max: MAX_BATCH_SIZE,
                  message: '请输入 1 到 16 的整数',
                },
              ]}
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
        <Col xs={24} sm={8}>
          <Form.Item
            name="web_memes_enabled"
            label="开启网络热梗搜索"
            preserve={false}
            style={{ marginBottom: 0 }}
            getValueProps={(value: boolean | undefined) => ({ checked: value ?? false })}
          >
            <Switch aria-label="开启网络热梗搜索" />
          </Form.Item>
        </Col>
      </Row>
      {loadFailed && (
        <Typography.Text type="secondary" style={{ display: 'block', marginTop: 8, fontSize: 12 }}>
          读取合批默认值失败，本次将使用服务配置。
        </Typography.Text>
      )}
    </div>
  )
}
