// 标签管理容器：仅展示标签库页（导入直接集成在标签库工具栏，完成时展示当次导入结果）。
import PageHeader from '../../components/ui/PageHeader'
import TagCatalog from './TagCatalog'

export default function TagManagement() {
  return (
    <div className="ui-page">
      <PageHeader
        title="标签管理"
        subtitle="浏览与维护标签层级目录、别名定义，支持 Excel / XML 标签文件导入与导出"
      />
      <TagCatalog />
    </div>
  )
}
