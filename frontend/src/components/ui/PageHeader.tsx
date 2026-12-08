import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ArrowLeftIcon } from './Icons'

interface PageHeaderProps {
  title: ReactNode
  subtitle?: ReactNode
  badge?: ReactNode
  backTo?: string
  backLabel?: string
  extra?: ReactNode
}

/** 统一页面顶部标题区：无多余卡片套框，建立清晰的一级信息锚点与右侧主操作位。 */
export default function PageHeader({
  title,
  subtitle,
  badge,
  backTo,
  backLabel,
  extra,
}: PageHeaderProps) {
  return (
    <header className="ui-page-header">
      <div className="ui-page-header-main">
        {backTo && (
          <Link to={backTo} className="ui-page-back">
            <ArrowLeftIcon />
            <span>{backLabel ?? '返回'}</span>
          </Link>
        )}
        <div className="ui-page-title-row">
          <h1 className="ui-page-title">{title}</h1>
          {badge}
        </div>
        {subtitle && <p className="ui-page-subtitle">{subtitle}</p>}
      </div>
      {extra && <div className="ui-page-extra">{extra}</div>}
    </header>
  )
}
