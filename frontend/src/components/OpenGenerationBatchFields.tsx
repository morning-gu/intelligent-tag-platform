import { Col, Form, Input, InputNumber, Radio, Row, Switch, Typography } from 'antd'
import { useEffect, useState } from 'react'
import {
  fetchOpenGenerationBatchDefaults,
  type OpenGenerationBatch,
  type OpenGenerationDefaults,
} from '../api/openGenerationBatch'

export interface OpenGenerationBatchDraft {
  scenes?: number | null
  directories?: number | null
  characters?: number | null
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
  if (
    !defaults ||
    (draft?.scenes == null && draft?.directories == null && draft?.characters == null)
  ) {
    return undefined
  }
  const characters = draft?.characters ?? defaults.characters
  return {
    scenes: draft?.scenes ?? defaults.scenes,
    directories: draft?.directories ?? defaults.directories,
    ...(characters != null ? { characters } : {}),
  }
}

const MIN_BATCH_SIZE = 1
const MAX_BATCH_SIZE = 16
const BATCH_FIELDS: ReadonlyArray<{
  key: keyof OpenGenerationBatch
  label: string
  extra?: string
}> = [
  { key: 'scenes', label: '每批场景数（j）' },
  { key: 'directories', label: '每批目录数（k）' },
  { key: 'characters', label: '每批角色数', extra: '仅控制角色级生成，不影响评分分组' },
]

export default function OpenGenerationBatchFields({
  defaults,
  loadFailed,
  showFilmReferencePool = false,
  defaultReferenceRoot,
}: {
  defaults?: OpenGenerationDefaults
  loadFailed: boolean
  showFilmReferencePool?: boolean
  defaultReferenceRoot?: string | null
}) {
  return (
    <div className="ui-subpanel" style={{ marginBottom: 16 }}>
      <Row gutter={[16, 12]} align="bottom">
        {BATCH_FIELDS.map(({ key, label, extra }) => (
          <Col xs={24} sm={8} key={key}>
            <Form.Item
              name={['generation_batch', key]}
              label={label}
              extra={extra}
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
                placeholder={defaults ? `默认 ${defaults[key] ?? 1}` : undefined}
                style={{ width: '100%' }}
              />
            </Form.Item>
          </Col>
        ))}
        <Col xs={24} sm={12}>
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
        <Col xs={24} sm={12}>
          <Form.Item
            noStyle
            shouldUpdate={(prev, cur) => prev.web_memes_enabled !== cur.web_memes_enabled}
          >
            {({ getFieldValue }) => (
              <Form.Item
                name="web_memes_provider"
                label="搜索引擎"
                initialValue="bocha"
                preserve={false}
                style={{ marginBottom: 0 }}
              >
                <Radio.Group
                  aria-label="搜索引擎"
                  disabled={getFieldValue('web_memes_enabled') !== true}
                  options={[
                    { value: 'qianfan', label: '千帆' },
                    { value: 'bocha', label: '博查' },
                  ]}
                />
              </Form.Item>
            )}
          </Form.Item>
        </Col>
        <Col xs={24} sm={12}>
          <Form.Item
            name="film_references_enabled"
            label="开启相似影片参考"
            preserve={false}
            style={{ marginBottom: 0 }}
            getValueProps={(value: boolean | undefined) => ({ checked: value ?? false })}
          >
            <Switch aria-label="开启相似影片参考" />
          </Form.Item>
        </Col>
        {showFilmReferencePool && (
          <Form.Item
            noStyle
            shouldUpdate={(prev, cur) =>
              prev.film_references_enabled !== cur.film_references_enabled
            }
          >
            {({ getFieldValue }) =>
              getFieldValue('film_references_enabled') === true ? (
                <Col xs={24}>
                  <Form.Item
                    name="film_references_dataset_root"
                    label="参考池数据集路径"
                    preserve={false}
                    style={{ marginBottom: 0 }}
                    extra="默认与评测同数据集（自动排除本次评测留出影片）；可改为其他数据集路径作为参考池"
                  >
                    <Input
                      aria-label="参考池数据集路径"
                      placeholder={
                        defaultReferenceRoot
                          ? `默认 ${defaultReferenceRoot}`
                          : '留空默认与评测同数据集，或输入其他数据集根目录'
                      }
                    />
                  </Form.Item>
                </Col>
              ) : null
            }
          </Form.Item>
        )}
      </Row>
      {loadFailed && (
        <Typography.Text type="secondary" style={{ display: 'block', marginTop: 8, fontSize: 12 }}>
          读取合批默认值失败，本次将使用服务配置。
        </Typography.Text>
      )}
    </div>
  )
}
