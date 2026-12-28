import { Form, Input, Modal, Select, message } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { fetchTagCatalog, type TagNode } from '../../api/catalog'
import type { ReviewActionPayload, ReviewItem } from '../../api/review'

interface ModifyFormValues {
  candidate_name?: string
  candidate_description?: string
  comment?: string
}

interface MergeFormValues {
  merge_to_tag_id?: string
  comment?: string
}

interface ReviewActionDialogsProps {
  modifyItem: ReviewItem | null
  mergeItem: ReviewItem | null
  onModifyClose: () => void
  onMergeClose: () => void
  onModifySubmit: (payload: ReviewActionPayload) => Promise<boolean>
  onMergeSubmit: (payload: ReviewActionPayload) => Promise<boolean>
}

function isGeneralizedValue(item: ReviewItem | null): boolean {
  return item !== null && item.tag_id !== null && item.tag_type === 'val_generalized'
}

export default function ReviewActionDialogs({
  modifyItem,
  mergeItem,
  onModifyClose,
  onMergeClose,
  onModifySubmit,
  onMergeSubmit,
}: ReviewActionDialogsProps) {
  const [modifyForm] = Form.useForm<ModifyFormValues>()
  const [mergeForm] = Form.useForm<MergeFormValues>()
  const [tagOptions, setTagOptions] = useState<TagNode[]>([])
  const [tagSearching, setTagSearching] = useState(false)
  const [modifySubmitting, setModifySubmitting] = useState(false)
  const [mergeSubmitting, setMergeSubmitting] = useState(false)

  const searchTags = useCallback(async (q: string) => {
    setTagSearching(true)
    try {
      const res = await fetchTagCatalog({ kind: 'tag', q: q || undefined, limit: 20 })
      setTagOptions(res.items)
    } catch {
      setTagOptions([])
    } finally {
      setTagSearching(false)
    }
  }, [])

  useEffect(() => {
    if (modifyItem === null) return
    modifyForm.resetFields()
    modifyForm.setFieldsValue({ candidate_name: modifyItem.tag_name })
  }, [modifyForm, modifyItem])

  useEffect(() => {
    if (mergeItem === null) return
    mergeForm.resetFields()
    let cancelled = false
    queueMicrotask(() => {
      if (!cancelled) void searchTags('')
    })
    return () => {
      cancelled = true
    }
  }, [mergeForm, mergeItem, searchTags])

  async function handleModifySubmit() {
    if (modifyItem === null) return
    let values: ModifyFormValues
    try {
      values = await modifyForm.validateFields()
    } catch {
      return
    }
    const candidateName = values.candidate_name?.trim()
    const candidateDescription = values.candidate_description?.trim()
    if (!candidateName && !candidateDescription) {
      message.warning(
        isGeneralizedValue(modifyItem)
          ? '请填写实际值'
          : '请至少填写一个修改字段（候选名/候选描述）',
      )
      return
    }
    const comment = values.comment?.trim() || undefined
    const updates: { candidate_name?: string; candidate_description?: string } = {}
    if (candidateName) updates.candidate_name = candidateName
    if (candidateDescription) updates.candidate_description = candidateDescription
    const payload: ReviewActionPayload =
      comment !== undefined ? { ...updates, comment } : updates

    setModifySubmitting(true)
    try {
      if (await onModifySubmit(payload)) onModifyClose()
    } finally {
      setModifySubmitting(false)
    }
  }

  async function handleMergeSubmit() {
    if (mergeItem === null) return
    let values: MergeFormValues
    try {
      values = await mergeForm.validateFields()
    } catch {
      return
    }
    const comment = values.comment?.trim() || undefined
    const mergeTo = values.merge_to_tag_id as string
    const payload: ReviewActionPayload =
      comment !== undefined
        ? { merge_to_tag_id: mergeTo, comment }
        : { merge_to_tag_id: mergeTo }

    setMergeSubmitting(true)
    try {
      if (await onMergeSubmit(payload)) onMergeClose()
    } finally {
      setMergeSubmitting(false)
    }
  }

  return (
    <>
      <Modal
        title={`修改标签：${modifyItem?.tag_name ?? ''}`}
        open={modifyItem !== null}
        okText="确定"
        cancelText="取消"
        confirmLoading={modifySubmitting}
        onOk={() => void handleModifySubmit()}
        onCancel={onModifyClose}
      >
        <Form form={modifyForm} layout="vertical" style={{ marginTop: 8 }}>
          <Form.Item
            name="candidate_name"
            label={isGeneralizedValue(modifyItem) ? '实际值' : '候选名'}
          >
            <Input />
          </Form.Item>
          {!isGeneralizedValue(modifyItem) && (
            <Form.Item name="candidate_description" label="候选描述">
              <Input.TextArea rows={2} />
            </Form.Item>
          )}
          <Form.Item name="comment" label="备注">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={`合并标签：${mergeItem?.tag_name ?? ''}`}
        open={mergeItem !== null}
        okText="确定"
        cancelText="取消"
        confirmLoading={mergeSubmitting}
        onOk={() => void handleMergeSubmit()}
        onCancel={onMergeClose}
      >
        <Form form={mergeForm} layout="vertical" style={{ marginTop: 8 }}>
          <Form.Item
            name="merge_to_tag_id"
            label="合并目标（库内标签）"
            extra="合并后库内标签保留为标准名，本行候选名记为它的别名；要新建标签请直接「通过」（按目录入库）"
            rules={[{ required: true, message: '请选择合并目标标签' }]}
          >
            <Select
              aria-label="搜索标准标签"
              showSearch
              filterOption={false}
              loading={tagSearching}
              onSearch={(q) => void searchTags(q)}
              options={tagOptions.map((t) => ({ value: t.id, label: t.name }))}
              placeholder="搜索并选择标准标签"
              style={{ width: '100%' }}
            />
          </Form.Item>
          <Form.Item name="comment" label="备注">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>
    </>
  )
}
