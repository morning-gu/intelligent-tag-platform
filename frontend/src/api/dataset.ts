// 数据集浏览 API（数据层重构 Task 12）：/dataset 端点族的类型契约与取数
// 函数。类型形状与后端 tagplatform/api/routers/dataset.py +
// tagplatform/schemas/content.py 的 ContentJSON（schema v1.0）一致：
// 内容管理页的数据源——设定数据集根（进程内 override，重启回落 settings
// 默认）→ 扫 data/<asset_id>/content.json 列资产 → 看单资产内容。
// 错误映射：坏根（不存在/非目录/零可加载资产）→ 422 带原因（失败不变更
// 生效值）；未知资产/无 content.json/坏 JSON/路径穿越形态 → 404。
// 场景行在 getAsset 边界拍平：后端 Scene 序列化为嵌套 time_range
// （TimeRange，校验 end_ms >= start_ms），页面消费扁平 start_ms/end_ms
// （场景时间轴与场景表的展示形态）——映射只做这一个键，其余字段透传。
import { apiFetch } from './client'

/** 当前生效的数据集根（override ?? settings 默认）与是否默认（重启后
 * override 消失 → 回落默认、is_default=true）。 */
export interface DatasetRootInfo {
  root: string
  is_default: boolean
}

/** 可浏览资产清单行（目录名 asset_id、标题、时长、角色数、场景数）。 */
export interface DatasetAsset {
  asset_id: string
  title: string
  duration_ms?: number | null
  character_count?: number
  scene_count?: number
}

/** 场景对白行（content.scenes[].dialogues，供场景详情展示）。 */
export interface DatasetDialogue {
  dialogue_id?: string | null
  speaker: string
  speaker_id?: string | null
  speaker_name?: string | null
  text: string
  start_ms: number
  end_ms: number
}

/** 场景展示子集（getAsset 拍平后的消费形态：time_range → start_ms/end_ms）。
 * SceneTimeline 消费 scene_id/start_ms/end_ms/description，其余键供详情
 * 面板表格列取用。 */
export interface DatasetScene {
  scene_id: string
  start_ms: number
  end_ms: number
  description: string
  /** 剧情地点与剧情时间（上游质量不保证，仅透传展示）。 */
  location?: string | null
  virtual_time?: string | null
  /** 场景整体氛围（mood 类标签的核心输入）。 */
  emotions?: string[]
  /** 本场景出场角色（对应 content.characters[].character_id）。 */
  character_ids?: string[]
  /** 本场景对白（speaker 为主展示字段，speaker_name 为上游冗余字段）。 */
  dialogues?: DatasetDialogue[]
}

/** 角色表行（content.characters[]：标签生成的人物线索）。 */
export interface DatasetCharacter {
  character_id: string
  name: string | null
  aliases: string[]
  description: string | null
  /** 对应的演员（上游加法字段，可缺省）。 */
  actor?: string | null
}

/** 单资产 ContentJSON 的消费形态（schema v1.0 + 上游扩展字段，场景行
 * 已拍平为 DatasetScene）。 */
export interface DatasetContent {
  schema_version: string
  asset: {
    asset_id: string | null
    asset_type: 'movie' | 'series' | 'scene'
    title: string
    duration_ms: number | null
    video_uri: string | null
    parent_id: string | null
    /** 内容语种（如 zh-CN），仅透传展示。 */
    language?: string | null
  }
  content: {
    summary: string
    scenes: DatasetScene[]
    characters: DatasetCharacter[]
  }
  metadata: {
    source: string
    model_version: string | null
    recognition_status: string
  }
}

/** ContentJSON 场景行的**线上形态**（schemas/content.py 的 Scene 序列化
 * 形状：时间区间为嵌套 time_range，TimeRange 校验 end_ms >= start_ms）。
 * 仅作 getAsset 的输入边界类型，页面一律消费拍平后的 DatasetScene。 */
interface ContentSceneWire {
  scene_id: string
  time_range: { start_ms: number; end_ms: number }
  description: string
  location?: string | null
  virtual_time?: string | null
  emotions?: string[]
  character_ids?: string[]
  dialogues?: DatasetDialogue[]
}

/** 单资产 ContentJSON 的线上形态（场景行带嵌套 time_range）。 */
interface DatasetContentWire {
  schema_version: string
  asset: DatasetContent['asset']
  content: {
    summary: string
    scenes: ContentSceneWire[]
    characters: DatasetCharacter[]
  }
  metadata: DatasetContent['metadata']
}

/** 线上形态 → 消费形态：逐场景拍平 time_range（其余键透传）。 */
function mapContent(wire: DatasetContentWire): DatasetContent {
  return {
    ...wire,
    content: {
      ...wire.content,
      scenes: wire.content.scenes.map(({ time_range, ...rest }) => ({
        ...rest,
        start_ms: time_range.start_ms,
        end_ms: time_range.end_ms,
      })),
    },
  }
}

/** 当前生效的数据集根（页面「当前生效」展示的服务端真相）。 */
export function getDatasetRoot(): Promise<DatasetRootInfo> {
  return apiFetch<DatasetRootInfo>('/api/v1/dataset/root')
}

/** 压缩包上传解压结果：产物根（已自动设为生效数据集根）与资产清单。 */
export interface DatasetUploadResult {
  root: string
  asset_ids: string[]
  dataset_root: string
}

/** 上传 zip/rar 压缩包解压为数据集并自动切根（测试自动化送测入口，
 * 仅 admin）。失败（不支持的格式 / 超过 2GB / 解压失败 / 布局不合规
 * data/<影片>/content.json / 加密包 / 路径穿越）→ 422 带 detail，经
 * ApiError 抛出（前端弹窗透出原因）。 */
export function uploadDatasetArchive(file: File): Promise<DatasetUploadResult> {
  const form = new FormData()
  form.append('archive', file)
  return apiFetch<DatasetUploadResult>('/api/v1/dataset/upload', {
    method: 'POST',
    body: form,
  })
}

/** 设置数据集根（进程内 override，重启回落默认；仅 admin——非 admin →
 * 403）。校验失败 → 422 带 detail 且不变更生效值；返回应用后的生效值。 */
export function setDatasetRoot(root: string): Promise<DatasetRootInfo> {
  return apiFetch<DatasetRootInfo>('/api/v1/dataset/root', {
    method: 'POST',
    body: JSON.stringify({ root }),
  })
}

/** 可浏览资产清单（data/&lt;asset_id&gt;/content.json 扫描，空/坏 JSON 目录
 * 跳过；缺根 → 空列表）。 */
export function listAssets(): Promise<DatasetAsset[]> {
  return apiFetch<DatasetAsset[]>('/api/v1/dataset/assets')
}

/** 单资产 ContentJSON（线上形态带嵌套 time_range，边界拍平为扁平
 * start_ms/end_ms；speak_id→speaker_id 改名在后端读入口完成）；
 * 未知资产/无 content.json/坏 JSON → 404（经 ApiError 抛出）。 */
export function getAsset(assetId: string): Promise<DatasetContent> {
  return apiFetch<DatasetContentWire>(`/api/v1/dataset/assets/${assetId}`).then(mapContent)
}

/** 场景关键帧图片地址（预览/详情面板直接作为 <img src> 使用）。 */
export function sceneKeyframeUrl(assetId: string, sceneId: string): string {
  return `/api/v1/dataset/assets/${encodeURIComponent(assetId)}/scenes/${encodeURIComponent(sceneId)}/keyframe`
}
