// 标签管理容器：仅展示标签库页（导入直接集成在标签库工具栏，完成时展示当次导入结果）。
import TagCatalog from './TagCatalog'

export default function TagManagement() {
  return (
    <div className="ui-page">
      <TagCatalog />
    </div>
  )
}
