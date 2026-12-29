// 数据驱动内容评审工作台：整片/场景/角色三种挂载层级共用一套三栏布局。
// 左侧导航内容来自 DatasetContent，右侧待审列表来自 ReviewItem，审核后整页重取。
import { Alert, Button, Empty, Popconfirm, Spin, Tag, Typography, message } from 'antd'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import {
  sceneKeyframeUrl,
  type DatasetCharacter,
  type DatasetDialogue,
  type DatasetScene,
} from '../../api/dataset'
import {
  formatTimestamp,
  reviewAssetTag,
  type ReviewAction,
  type ReviewActionPayload,
  type ReviewItem,
} from '../../api/review'
import { formatDuration } from '../../api/time'
import { ArrowLeftIcon } from '../../components/ui/Icons'
import { ORIGIN_COLORS, ORIGIN_LABELS } from '../../shared/labels'
import ReviewActionDialogs from './ReviewActionDialogs'
import { useContentReviewWorkspace } from './useContentReviewWorkspace'
import './ContentReviewWorkspace.css'

type TargetType = 'content' | 'scene' | 'character'

const TARGET_TYPE_OPTIONS = [
  { label: '整片视图', value: 'content' },
  { label: '场景视图', value: 'scene' },
  { label: '角色视图', value: 'character' },
]

const MAIN_CHARACTER_LIMIT = 10

const SCENE_REF_RE = /scene_\d+/g

const ASSET_TYPE_LABELS: Record<string, string> = {
  movie: '电影',
  series: '剧集',
  scene: '场景',
}

interface TranscriptLine {
  key: string
  label: string
  time: number
  text: string
}

function Transcript({ lines, emptyText }: {
  lines: TranscriptLine[]
  emptyText: string
}) {
  if (lines.length === 0) {
    return <Typography.Text type="secondary">{emptyText}</Typography.Text>
  }
  return (
    <div className="crw-transcript">
      {lines.map((line) => (
        <div key={line.key} className="crw-transcript-line">
          <span className="crw-transcript-label">{line.label}</span>
          <span className="crw-transcript-time">{formatTimestamp(line.time)}</span>
          <span className="crw-transcript-text">{line.text}</span>
        </div>
      ))}
    </div>
  )
}

function speakerOf(
  dialogue: DatasetDialogue,
  characters: DatasetCharacter[],
): string {
  return (
    dialogue.speaker_name ??
    characters.find((character) => character.character_id === dialogue.speaker_id)?.name ??
    characters.find((character) => character.character_id === dialogue.speaker)?.name ??
    dialogue.speaker_id ??
    dialogue.speaker
  )
}

function textOrFallback(value: string | null | undefined): string {
  const trimmed = value?.trim()
  return trimmed === undefined || trimmed === '' ? '历史数据未留痕' : trimmed
}

const NOT_PRODUCED = '未产出（not produced）'
const NOT_APPLICABLE = '不适用（not applicable）'

const EVIDENCE_LEG_LABELS: Record<string, string> = {
  desc: '场景描述',
  dialogue: '场景台词',
  visual: '关键画面',
}

function optionalDimension<T>(
  value: T | null | undefined,
  applicable: boolean,
  format: (value: T) => string,
): string {
  if (value === null || value === undefined) {
    return applicable ? NOT_PRODUCED : NOT_APPLICABLE
  }
  return format(value)
}

function formatEvidenceScoreLines(
  scores: Record<string, number>,
  reasons?: Record<string, string> | null,
): string[] {
  const entries = Object.entries(scores)
  if (entries.length === 0) return [NOT_PRODUCED]
  return entries
    .map(([key, score]) => {
      const label = EVIDENCE_LEG_LABELS[key] ?? key
      const reason = reasons?.[key]?.trim()
      return reason === undefined || reason === ''
        ? `${label}(${score})`
        : `${label}(${score}): ${reason}`
    })
}

function formatQualityPassed(passed: boolean): string {
  return passed ? '通过' : '未通过'
}

function reasonOrFallback(value: string | null | undefined, applicable: boolean): string {
  const trimmed = value?.trim()
  if (trimmed === undefined || trimmed === '') {
    return applicable ? NOT_PRODUCED : NOT_APPLICABLE
  }
  return trimmed
}

function canModify(item: ReviewItem): boolean {
  return item.tag_id === null || item.tag_type === 'val_generalized'
}

function sceneHasCharacter(scene: DatasetScene, characterId: string): boolean {
  return (
    scene.character_ids?.includes(characterId) === true ||
    scene.dialogues?.some(
      (dialogue) => dialogue.speaker_id === characterId || dialogue.speaker === characterId,
    ) === true
  )
}

function collectEvidenceSceneIds(
  item: ReviewItem,
  sceneById: Map<string, DatasetScene>,
): string[] {
  const refs = [
    ...item.evidence.flatMap((evidence) => [evidence.scene_id, evidence.description]),
    item.content_relevance_reason ?? '',
    ...Object.values(item.evidence_reasons ?? {}),
  ]
  const ids: string[] = []
  const seen = new Set<string>()
  for (const ref of refs) {
    for (const rawId of ref.match(SCENE_REF_RE) ?? []) {
      let sceneId = rawId
      if (!sceneById.has(sceneId)) {
        const number = sceneId.slice('scene_'.length)
        if (number.length < 3) sceneId = `scene_${number.padStart(3, '0')}`
      }
      if (!sceneById.has(sceneId) || seen.has(sceneId)) continue
      seen.add(sceneId)
      ids.push(sceneId)
    }
  }
  return ids
}

export default function ContentReviewWorkspace() {
  const { assetId = '' } = useParams()
  const { loading, error, content, items, reload } = useContentReviewWorkspace(assetId)
  const [targetType, setTargetType] = useState<TargetType>('content')
  const [selectedSceneId, setSelectedSceneId] = useState('')
  const [selectedCharacterId, setSelectedCharacterId] = useState('')
  const [selectedTagId, setSelectedTagId] = useState<number | null>(null)
  const [reviewingAction, setReviewingAction] = useState<ReviewAction | null>(null)
  const [editing, setEditing] = useState<ReviewItem | null>(null)
  const [merging, setMerging] = useState<ReviewItem | null>(null)

  const scenes = useMemo(() => content?.content.scenes ?? [], [content])
  const characters = useMemo(() => content?.content.characters ?? [], [content])

  const taggedSceneIds = useMemo(
    () =>
      new Set(
        items
          .filter((item) => item.target_type === 'scene' && typeof item.target_id === 'string')
          .map((item) => item.target_id),
      ),
    [items],
  )
  const taggedCharacterIds = useMemo(
    () =>
      new Set(
        items
          .filter(
            (item) => item.target_type === 'character' && typeof item.target_id === 'string',
          )
          .map((item) => item.target_id),
      ),
    [items],
  )
  const sceneNavigationScenes = useMemo(
    () => scenes.filter((scene) => taggedSceneIds.has(scene.scene_id)),
    [scenes, taggedSceneIds],
  )
  const characterNavigationCharacters = useMemo(
    () => characters.filter((character) => taggedCharacterIds.has(character.character_id)),
    [characters, taggedCharacterIds],
  )

  useEffect(() => {
    if (sceneNavigationScenes.length === 0) {
      if (selectedSceneId !== '') setSelectedSceneId('')
      return
    }
    if (!sceneNavigationScenes.some((scene) => scene.scene_id === selectedSceneId)) {
      setSelectedSceneId(sceneNavigationScenes[0].scene_id)
    }
  }, [sceneNavigationScenes, selectedSceneId])

  useEffect(() => {
    if (characterNavigationCharacters.length === 0) {
      if (selectedCharacterId !== '') setSelectedCharacterId('')
      return
    }
    if (
      !characterNavigationCharacters.some(
        (character) => character.character_id === selectedCharacterId,
      )
    ) {
      setSelectedCharacterId(characterNavigationCharacters[0].character_id)
    }
  }, [characterNavigationCharacters, selectedCharacterId])

  const filteredTags = useMemo(() => {
    return items.filter((item) => {
      if (item.target_type !== targetType) return false
      if (targetType === 'scene') return item.target_id === selectedSceneId
      if (targetType === 'character') return item.target_id === selectedCharacterId
      return true
    })
  }, [items, targetType, selectedSceneId, selectedCharacterId])

  const selectedScene = useMemo(
    () => scenes.find((scene) => scene.scene_id === selectedSceneId) ?? null,
    [scenes, selectedSceneId],
  )
  const selectedCharacter = useMemo(
    () =>
      characters.find((character) => character.character_id === selectedCharacterId) ?? null,
    [characters, selectedCharacterId],
  )
  const selectedTag = useMemo(
    () => filteredTags.find((item) => item.id === selectedTagId) ?? filteredTags[0] ?? null,
    [filteredTags, selectedTagId],
  )

  const evidenceScenes = useMemo(() => {
    const sceneById = new Map(scenes.map((scene) => [scene.scene_id, scene]))
    if (selectedTag === null) return []
    return collectEvidenceSceneIds(selectedTag, sceneById)
      .map((sceneId) => sceneById.get(sceneId))
      .filter((scene): scene is DatasetScene => scene !== undefined)
  }, [scenes, selectedTag])

  const contentScenes = evidenceScenes.length > 0 ? evidenceScenes : scenes

  const sceneCharacters = useMemo(() => {
    if (selectedScene === null) return []
    const ids = new Set([
      ...(selectedScene.character_ids ?? []),
      ...(selectedScene.dialogues ?? []).flatMap((dialogue) =>
        [dialogue.speaker_id, dialogue.speaker].filter((id): id is string => id !== null),
      ),
    ])
    return characters.filter((character) => ids.has(character.character_id))
  }, [characters, selectedScene])

  const characterScenes = useMemo(
    () =>
      selectedCharacter === null
        ? []
        : scenes.filter((scene) => sceneHasCharacter(scene, selectedCharacter.character_id)),
    [scenes, selectedCharacter],
  )

  const characterDialogues = useMemo(() => {
    if (selectedCharacter === null) return []
    return scenes.flatMap((scene) =>
      (scene.dialogues ?? [])
        .filter(
          (dialogue) =>
            dialogue.speaker_id === selectedCharacter.character_id ||
            dialogue.speaker === selectedCharacter.character_id,
        )
        .map((dialogue, index) => ({
          key: `${scene.scene_id}-${dialogue.dialogue_id ?? index}`,
          label: scene.scene_id,
          time: dialogue.start_ms,
          text: dialogue.text,
        })),
    )
  }, [scenes, selectedCharacter])

  const handleSceneClick = useCallback((scene: DatasetScene) => {
    setSelectedSceneId(scene.scene_id)
  }, [])

  const handleCharacterClick = useCallback((character: DatasetCharacter) => {
    setSelectedCharacterId(character.character_id)
  }, [])

  function handleEnterScene(scene: DatasetScene) {
    setSelectedSceneId(scene.scene_id)
    setTargetType('scene')
  }

  function handleTagClick(item: ReviewItem) {
    setSelectedTagId(item.id)
    if (item.target_type === 'scene' && typeof item.target_id === 'string') {
      setSelectedSceneId(item.target_id)
    }
    if (item.target_type === 'character' && typeof item.target_id === 'string') {
      setSelectedCharacterId(item.target_id)
    }
  }

  async function handleReview(
    item: ReviewItem,
    action: ReviewAction,
    payload?: ReviewActionPayload,
  ): Promise<boolean> {
    setReviewingAction(action)
    try {
      await reviewAssetTag(item.id, action, payload)
      if (action === 'modify') message.success('已修改并通过')
      else if (action === 'merge') message.success('已合并到目标标签')
      else message.success(action === 'approve' ? '已通过' : '已拒绝')
      await reload()
      return true
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        message.error('该标签已被他人处理，已刷新最新状态')
        await reload()
      } else {
        message.error(err instanceof Error ? err.message : '操作失败')
      }
      return false
    } finally {
      setReviewingAction(null)
    }
  }

  async function submitModify(payload: ReviewActionPayload): Promise<boolean> {
    if (editing === null) return false
    return handleReview(editing, 'modify', payload)
  }

  async function submitMerge(payload: ReviewActionPayload): Promise<boolean> {
    if (merging === null) return false
    return handleReview(merging, 'merge', payload)
  }

  if (error !== null) {
    return (
      <div className="ui-page">
        <Link to="/review" className="ui-page-back">
          <ArrowLeftIcon />
          <span>返回审核中心</span>
        </Link>
        <Alert type="error" showIcon title="内容评审数据加载失败" description={error} />
      </div>
    )
  }

  if (loading && content === null) {
    return (
      <div className="crw-loading">
        <Spin data-testid="content-review-loading" />
      </div>
    )
  }

  if (content === null) {
    return (
      <div className="ui-surface crw-empty-surface">
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未找到资产内容" />
      </div>
    )
  }

  const durationMs =
    content.asset.duration_ms ?? scenes.reduce((max, scene) => Math.max(max, scene.end_ms), 0)
  const assetTitle = content.asset.title || items[0]?.asset_title || assetId
  const tagCount = items.length
  const metaItems = [
    { label: '资产 ID', value: assetId },
    {
      label: '类型',
      value: ASSET_TYPE_LABELS[content.asset.asset_type] ?? content.asset.asset_type,
    },
    { label: '时长', value: formatDuration(durationMs) },
    { label: '语种', value: content.asset.language ?? '—' },
    { label: '内容来源', value: content.metadata.source },
    { label: '场景数', value: `${scenes.length} 个` },
    { label: '角色数', value: `${characters.length} 个` },
    { label: '待审标签', value: `${tagCount} 条` },
  ]

  const tagEmptyText =
    targetType === 'scene'
      ? '该场景暂无标签'
      : targetType === 'character'
        ? '该角色暂无标签'
        : '当前资产暂无整片标签'
  const evidenceDimensionApplicable = selectedTag?.origin === 'closed'
  const openQualityApplicable = selectedTag?.origin === 'open'
  const selectedTagPending = selectedTag?.review_status === 'pending'
  const selectedTagDerived = selectedTag?.candidate_sources?.includes('web_derived') ?? false

  return (
    <div className="ui-page ui-page--dense content-review-workspace">
      <section className="ui-surface crw-header">
        <div className="crw-header-row">
          <div className="crw-header-title">
            <Link to="/review" className="ui-page-back">
              <ArrowLeftIcon />
              <span>返回审核中心</span>
            </Link>
            <h2 className="ui-surface-title crw-title">{assetTitle}</h2>
          </div>
          <div className="crw-target-switch" role="group" aria-label="挂载层级">
            {TARGET_TYPE_OPTIONS.map((option) => (
              <button
                key={option.value}
                type="button"
                className="crw-target-switch-button"
                aria-pressed={targetType === option.value}
                onClick={() => setTargetType(option.value as TargetType)}
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>
        <div className="ui-meta-strip">
          {metaItems.map((item) => (
            <div key={item.label} className="ui-meta-pair">
              <span className="ui-meta-key">{item.label}</span>
              <span className="ui-meta-val">{item.value}</span>
            </div>
          ))}
        </div>
      </section>

      <div className="crw-grid">
        <aside className="ui-rail crw-target-rail">
          <header className="ui-rail-header">
            <h3 className="ui-rail-title">
              {targetType === 'content'
                ? '整片概览'
                : targetType === 'scene'
                  ? '场景导航'
                  : '角色导航'}
            </h3>
            {targetType !== 'content' && (
              <span className="ui-count-pill">
                {targetType === 'scene'
                  ? sceneNavigationScenes.length
                  : characterNavigationCharacters.length}
              </span>
            )}
          </header>

          <div className="ui-rail-body crw-target-list">
            {targetType === 'content' && (
              <div className="crw-overview">
                <div className="crw-overview-stats">
                  <span>片长</span>
                  <strong>{formatDuration(durationMs)}</strong>
                  <span>场景</span>
                  <strong>{scenes.length} 个</strong>
                  <span>角色</span>
                  <strong>{characters.length} 个</strong>
                  <span>整片标签</span>
                  <strong>{filteredTags.length} 条</strong>
                </div>
                <div className="crw-overview-characters">
                  <span className="crw-section-label">主要角色</span>
                  <div className="crw-character-buttons">
                    {characters.slice(0, MAIN_CHARACTER_LIMIT).map((character) => (
                      <button
                        key={character.character_id}
                        type="button"
                        className="crw-character-button"
                        onClick={() => {
                          handleCharacterClick(character)
                          setTargetType('character')
                        }}
                      >
                        <span>{character.name ?? character.character_id}</span>
                        <small>{character.actor ?? character.aliases[0] ?? '—'}</small>
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {targetType === 'scene' &&
              sceneNavigationScenes.map((scene) => {
                const active = scene.scene_id === selectedSceneId
                return (
                  <button
                    key={scene.scene_id}
                    type="button"
                    className={`ui-rail-item crw-scene-item${active ? ' ui-rail-item--active' : ''}`}
                    onClick={() => handleSceneClick(scene)}
                  >
                    <span className="crw-scene-thumb">
                      <img
                        src={sceneKeyframeUrl(assetId, scene.scene_id)}
                        alt={`${scene.scene_id} 场景缩略图`}
                      />
                    </span>
                    <span className="crw-scene-copy">
                      <span className="crw-scene-id">{scene.scene_id}</span>
                      <span className="crw-scene-time">
                        {formatTimestamp(scene.start_ms)} - {formatTimestamp(scene.end_ms)}
                      </span>
                      <span className="crw-scene-desc">{scene.description}</span>
                    </span>
                  </button>
                )
              })}

            {targetType === 'character' &&
              characterNavigationCharacters.map((character) => {
                const active = character.character_id === selectedCharacterId
                return (
                  <button
                    key={character.character_id}
                    type="button"
                    className={`ui-rail-item crw-character-item${active ? ' ui-rail-item--active' : ''}`}
                    onClick={() => handleCharacterClick(character)}
                  >
                    <span className="crw-character-copy">
                      <span className="crw-character-name">
                        {character.name ?? character.character_id}
                      </span>
                      <span className="crw-character-aliases">
                        {character.aliases.length > 0 ? character.aliases.join('、') : '—'}
                      </span>
                      <span className="crw-character-desc">{character.description ?? '—'}</span>
                    </span>
                  </button>
                )
              })}
          </div>
        </aside>

        <section className="ui-surface crw-viewer">
          {targetType === 'content' && (
            <div className="crw-content-view">
              <div className="crw-summary-block">
                <span className="crw-section-label">影片概要</span>
                <p className="crw-summary">{content.content.summary}</p>
              </div>
              <div className="crw-content-scenes">
                {contentScenes.map((scene) => (
                  <article key={scene.scene_id} className="crw-content-scene">
                    <button
                      type="button"
                      className="crw-content-scene-head"
                      onClick={() => handleEnterScene(scene)}
                    >
                      <span className="crw-content-scene-thumb">
                        <img
                          src={sceneKeyframeUrl(assetId, scene.scene_id)}
                          alt={`${scene.scene_id} 关键帧`}
                        />
                      </span>
                      <span className="crw-content-scene-meta">
                        <span className="crw-content-scene-id">{scene.scene_id}</span>
                        <span className="crw-content-scene-time">
                          {formatTimestamp(scene.start_ms)} - {formatTimestamp(scene.end_ms)}
                        </span>
                        <span className="crw-content-scene-location">
                          {scene.location ?? '未记录地点'}
                        </span>
                        <span className="crw-content-scene-hint">查看场景详情</span>
                      </span>
                    </button>
                    <div className="crw-content-scene-body">
                      <p className="crw-content-scene-desc">{scene.description}</p>
                      <Transcript
                        lines={(scene.dialogues ?? []).map((dialogue, index) => ({
                          key: dialogue.dialogue_id ?? `${scene.scene_id}-${index}`,
                          label: speakerOf(dialogue, characters),
                          time: dialogue.start_ms,
                          text: dialogue.text,
                        }))}
                        emptyText="本场景无台词"
                      />
                    </div>
                  </article>
                ))}
              </div>
            </div>
          )}

          {targetType === 'scene' && selectedScene !== null && (
            <div className="crw-scene-view">
              <div className="crw-main-frame">
                <img
                  src={sceneKeyframeUrl(assetId, selectedScene.scene_id)}
                  alt={`${selectedScene.scene_id} 场景主图`}
                />
                <div className="crw-frame-meta">
                  <span>
                    {formatTimestamp(selectedScene.start_ms)} -{' '}
                    {formatTimestamp(selectedScene.end_ms)}
                  </span>
                </div>
              </div>
              <div className="crw-scene-detail">
                <div className="crw-scene-detail-header">
                  <span className="crw-section-label">场景内容</span>
                  <div className="crw-scene-tags">
                    {selectedScene.location && <Tag>{selectedScene.location}</Tag>}
                    {selectedScene.emotions?.map((emotion) => (
                      <Tag key={emotion} color="geekblue">
                        {emotion}
                      </Tag>
                    ))}
                  </div>
                </div>
                <p className="crw-scene-description">{selectedScene.description}</p>
                {sceneCharacters.length > 0 && (
                  <div className="crw-scene-characters">
                    <span className="crw-scene-characters-label">出场角色</span>
                    <div className="crw-scene-character-chips">
                      {sceneCharacters.map((character) => (
                        <button
                          key={character.character_id}
                          type="button"
                          className="crw-scene-character-chip"
                          onClick={() => {
                            handleCharacterClick(character)
                            setTargetType('character')
                          }}
                        >
                          {character.name ?? character.character_id}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
                <Transcript
                  lines={(selectedScene.dialogues ?? []).map((dialogue, index) => ({
                    key: dialogue.dialogue_id ?? `${selectedScene.scene_id}-${index}`,
                    label: speakerOf(dialogue, characters),
                    time: dialogue.start_ms,
                    text: dialogue.text,
                  }))}
                  emptyText="本场景无台词"
                />
              </div>
              <div className="crw-scene-locator">
                <div className="crw-scene-locator-header">
                  <span>场景定位</span>
                  <span className="crw-scene-locator-time">
                    {formatTimestamp(selectedScene.start_ms)} -{' '}
                    {formatTimestamp(selectedScene.end_ms)}
                  </span>
                </div>
                <div className="crw-scene-locator-track">
                  <span
                    className="crw-scene-locator-range"
                    style={{
                      left: `${durationMs > 0 ? (selectedScene.start_ms / durationMs) * 100 : 0}%`,
                      width: `${
                        durationMs > 0
                          ? ((selectedScene.end_ms - selectedScene.start_ms) / durationMs) * 100
                          : 100
                      }%`,
                    }}
                  />
                </div>
              </div>
            </div>
          )}

          {targetType === 'character' && selectedCharacter !== null && (
            <div className="crw-character-view">
              <div className="crw-character-card">
                <div className="crw-character-card-title">
                  <Typography.Text strong>
                    角色：{selectedCharacter.name ?? selectedCharacter.character_id}
                  </Typography.Text>
                  <Tag color="magenta">人物</Tag>
                </div>
                <div className="crw-character-card-meta">
                  <span>别名：{selectedCharacter.aliases.join('、') || '—'}</span>
                  <span>演员：{selectedCharacter.actor ?? '—'}</span>
                </div>
                <p className="crw-character-card-desc">
                  {selectedCharacter.description ?? '暂无角色描述'}
                </p>
              </div>
              <div className="crw-character-dialogues">
                <div className="crw-dialogues-header">
                  <span className="crw-section-label">角色台词</span>
                  <span className="ui-count-pill">{characterDialogues.length} 条</span>
                </div>
                <Transcript lines={characterDialogues} emptyText="该角色暂无台词" />
              </div>
              <div className="crw-character-scenes">
                {characterScenes.map((scene) => (
                  <button
                    key={scene.scene_id}
                    type="button"
                    className="crw-character-scene"
                    onClick={() => handleSceneClick(scene)}
                  >
                    <img
                      src={sceneKeyframeUrl(assetId, scene.scene_id)}
                      alt={`${scene.scene_id} 角色出现关键帧`}
                    />
                    <span className="crw-character-scene-copy">
                      <span>{scene.scene_id}</span>
                      <span>
                        {formatTimestamp(scene.start_ms)} - {formatTimestamp(scene.end_ms)}
                      </span>
                      <span>{scene.description}</span>
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}

          {targetType !== 'content' && evidenceScenes.length > 0 && (
            <div className="crw-evidence-section">
              <div className="crw-evidence-header">
                <span className="crw-section-label">标签证据</span>
                <span className="ui-count-pill">{evidenceScenes.length} 条</span>
              </div>
              <div className="crw-evidence-list">
                {evidenceScenes.map((scene) => (
                  <button
                    key={scene.scene_id}
                    type="button"
                    className="crw-evidence-item"
                    onClick={() => handleSceneClick(scene)}
                  >
                    <span className="crw-evidence-thumb">
                      <img
                        src={sceneKeyframeUrl(assetId, scene.scene_id)}
                        alt={`${scene.scene_id} 证据关键帧`}
                      />
                    </span>
                    <span className="crw-evidence-copy">
                      <span className="crw-evidence-scene">{scene.scene_id}</span>
                      <span className="crw-evidence-time">
                        {formatTimestamp(scene.start_ms)} - {formatTimestamp(scene.end_ms)}
                      </span>
                      <span className="crw-evidence-desc">{scene.description}</span>
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>

        <aside className="ui-rail crw-tag-rail">
          <header className="ui-rail-header">
            <h3 className="ui-rail-title">标签审核</h3>
            <span className="ui-count-pill">{filteredTags.length}</span>
          </header>

          <div className="crw-tag-panel">
            {selectedTag === null ? (
              <div className="crw-tag-empty">
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={tagEmptyText} />
              </div>
            ) : (
              <>
                <div className="crw-selected-tag">
                  <div className="crw-selected-tag-body">
                    <div className="crw-tag-profile">
                      <div className="crw-tag-profile-title">
                        <span className="crw-tag-profile-name">{selectedTag.tag_name}</span>
                        <span className="crw-tag-profile-directory">
                          {selectedTag.dir_path ?? selectedTag.dir_name ?? '—'}
                        </span>
                      </div>
                      <p className="crw-tag-profile-description">
                        {textOrFallback(selectedTag.description)}
                      </p>
                    </div>
                    <div className="crw-tag-scores">
                      <div>
                        <span>置信度</span>
                        <strong>
                          {selectedTag.confidence === null
                            ? '暂无'
                            : `${Math.round(selectedTag.confidence * 100)}%`}
                        </strong>
                      </div>
                      <div>
                        <span>相关度</span>
                        <strong>
                          {selectedTag.relevance === null
                            ? '暂无'
                            : `${Math.round(selectedTag.relevance * 100)}%`}
                        </strong>
                      </div>
                    </div>
                    <div className="crw-tag-analysis">
                      <div className="crw-tag-reason">
                        <span>内容相关原因</span>
                        <p>{textOrFallback(selectedTag.content_relevance_reason)}</p>
                      </div>
                      {evidenceDimensionApplicable && (
                        <div className="crw-tag-reason">
                          <span>证据明细评分</span>
                          <p className="crw-evidence-score-lines">
                            {formatEvidenceScoreLines(
                              selectedTag.evidence_scores ?? {},
                              selectedTag.evidence_reasons,
                            ).map((line) => (
                              <span key={line}>{line}</span>
                            ))}
                          </p>
                        </div>
                      )}
                    </div>
                    <div className="crw-tag-details">
                      {openQualityApplicable && (
                        <div>
                          <span>语义质量</span>
                          <p>
                            {optionalDimension(
                              selectedTag.semantic_quality_score,
                              openQualityApplicable,
                              (score) => `${score} / 5`,
                            )}
                          </p>
                        </div>
                      )}
                      {openQualityApplicable && (
                        <div>
                          <span>标签价值</span>
                          <p>
                            {optionalDimension(
                              selectedTag.tag_value_score,
                              openQualityApplicable,
                              (score) => `${score} / 5`,
                            )}
                          </p>
                        </div>
                      )}
                      {openQualityApplicable && (
                        <div>
                          <span>质量决策</span>
                          <p>
                            {optionalDimension(
                              selectedTag.quality_passed,
                              openQualityApplicable,
                              formatQualityPassed,
                            )}
                          </p>
                        </div>
                      )}
                      {openQualityApplicable && (
                        <div className="crw-tag-detail-wide">
                          <span>质量决策理由</span>
                          <p>
                            {reasonOrFallback(
                              selectedTag.quality_decision_reason,
                              openQualityApplicable,
                            )}
                          </p>
                        </div>
                      )}
                    </div>
                  </div>
                  <div className="crw-actions">
                    <Popconfirm
                      title="确认通过该标签？"
                      okText="确定"
                      cancelText="取消"
                      onConfirm={() => void handleReview(selectedTag, 'approve')}
                    >
                      <Button
                        type="primary"
                        size="small"
                        disabled={!selectedTagPending}
                        loading={reviewingAction === 'approve'}
                      >
                        通过
                      </Button>
                    </Popconfirm>
                    <Popconfirm
                      title="确认拒绝该标签？"
                      okText="确定"
                      cancelText="取消"
                      onConfirm={() => void handleReview(selectedTag, 'reject')}
                    >
                      <Button
                        danger
                        size="small"
                        disabled={!selectedTagPending}
                        loading={reviewingAction === 'reject'}
                      >
                        拒绝
                      </Button>
                    </Popconfirm>
                    <Button
                      size="small"
                      disabled={!selectedTagPending || !canModify(selectedTag)}
                      title={canModify(selectedTag) ? undefined : '库内固定值标签不支持修改'}
                      onClick={() => setEditing(selectedTag)}
                    >
                      修改
                    </Button>
                    <Button
                      size="small"
                      disabled={!selectedTagPending || selectedTagDerived}
                      title={selectedTagDerived ? '影片独立热梗不支持合并' : undefined}
                      onClick={() => setMerging(selectedTag)}
                    >
                      合并
                    </Button>
                  </div>
                </div>

                <div className="crw-tag-list">
                  {filteredTags.map((item) => {
                    const active = item.id === selectedTag.id
                    return (
                      <button
                        key={item.id}
                        type="button"
                        className={`crw-tag-item${active ? ' crw-tag-item--active' : ''}`}
                        onClick={() => handleTagClick(item)}
                      >
                        <span className="crw-tag-item-name">{item.tag_name}</span>
                        <span className="crw-tag-item-directory">
                          {item.dir_name ?? item.dir_path ?? '—'}
                        </span>
                        <Tag color={ORIGIN_COLORS[item.origin] ?? 'default'}>
                          {ORIGIN_LABELS[item.origin] ?? item.origin}
                        </Tag>
                        <span className="crw-tag-item-confidence">
                          {item.confidence === null
                            ? '暂无'
                            : `${Math.round(item.confidence * 100)}%`}
                        </span>
                      </button>
                    )
                  })}
                </div>
              </>
            )}
          </div>
        </aside>
      </div>

      <ReviewActionDialogs
        modifyItem={editing}
        mergeItem={merging}
        onModifyClose={() => setEditing(null)}
        onMergeClose={() => setMerging(null)}
        onModifySubmit={submitModify}
        onMergeSubmit={submitMerge}
      />
    </div>
  )
}
