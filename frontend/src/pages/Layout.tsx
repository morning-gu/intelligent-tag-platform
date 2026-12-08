// 主布局：轻盈浅色可折叠侧栏（分组导航，核心工作流 + admin 专属评测与配置）
// + 顶部半透明吸顶栏（当前模块上下文 + 用户身份芯片 + 登出）。
// 登录用户经路由门禁（RequireAuth）的 Outlet context 注入，本组件只读不请求。
import { Button, Layout as AntLayout, Menu } from 'antd'
import type { MenuProps } from 'antd'
import { useState } from 'react'
import { Outlet, useLocation, useNavigate, useOutletContext } from 'react-router-dom'
import { logout, type UserBrief } from '../api/client'
import {
  AssetsIcon,
  BrandMark,
  ClosedEvalIcon,
  ConfigIcon,
  DashboardIcon,
  LogoutIcon,
  OpenEvalIcon,
  ReviewIcon,
  SidebarCollapseIcon,
  TagsIcon,
  TasksIcon,
  WebSearchIcon,
} from '../components/ui/Icons'

/** RequireAuth 经 Outlet context 传给下游页面的登录态。 */
export interface AuthedOutlet {
  user: UserBrief
}

/** 菜单项数组类型（去掉 MenuProps['items'] 的可选外层，便于展开复用）。 */
type MenuItems = NonNullable<MenuProps['items']>

/** 静态菜单项（全员可见，顺序即模块顺序：工作台→标签管理→内容管理→内容打标→审核中心）。 */
const BASE_MENU_ITEMS: MenuItems = [
  { key: '/', label: '工作台', icon: <DashboardIcon /> },
  { key: '/tags', label: '标签管理', icon: <TagsIcon /> },
  { key: '/assets', label: '内容管理', icon: <AssetsIcon /> },
  { key: '/tasks', label: '内容打标', icon: <TasksIcon /> },
  { key: '/review', label: '审核中心', icon: <ReviewIcon /> },
]

/** admin 专属菜单项（闭环评测 + 开放评测 + 联网搜索评测 + 配置管理）。 */
const ADMIN_MENU_ITEMS: MenuItems = [
  { key: '/eval-closed', label: '闭环评测', icon: <ClosedEvalIcon /> },
  { key: '/eval-open', label: '开放评测', icon: <OpenEvalIcon /> },
  { key: '/eval-websearch', label: '联网搜索评测', icon: <WebSearchIcon /> },
  { key: '/config', label: '配置管理', icon: <ConfigIcon /> },
]

/** 路径前缀 → 顶部栏上下文标题。 */
const ROUTE_CONTEXT_LABELS: Record<string, string> = {
  '/': '工作台',
  '/tags': '标签管理',
  '/assets': '内容管理',
  '/tasks': '内容打标',
  '/review': '审核中心',
  '/eval-closed': '闭环评测',
  '/eval-open': '开放评测',
  '/eval-websearch': '联网搜索评测',
  '/config': '配置管理',
}

const ROLE_LABELS: Record<string, string> = {
  admin: '管理员',
  reviewer: '审核员',
}

const { Sider, Header, Content } = AntLayout

function resolveSelectedKey(pathname: string): string {
  if (pathname.startsWith('/assets/')) return '/assets'
  return pathname
}

function resolveContextLabel(pathname: string): string {
  if (pathname.startsWith('/assets/')) return '内容管理 / 资产详情'
  return ROUTE_CONTEXT_LABELS[pathname] ?? '影视智能标签平台'
}

export default function Layout() {
  const { user } = useOutletContext<AuthedOutlet>()
  const navigate = useNavigate()
  const location = useLocation()
  const [collapsed, setCollapsed] = useState(false)

  const selectedKey = resolveSelectedKey(location.pathname)
  const items: MenuItems = collapsed
    ? [...BASE_MENU_ITEMS, ...(user.role === 'admin' ? ADMIN_MENU_ITEMS : [])]
    : [
        { type: 'group', key: 'group-core', label: '核心工作流', children: BASE_MENU_ITEMS },
        ...(user.role === 'admin'
          ? [{ type: 'group' as const, key: 'group-admin', label: '评测与配置', children: ADMIN_MENU_ITEMS }]
          : []),
      ]

  async function handleLogout() {
    try {
      await logout()
    } finally {
      // 登出接口幂等（仅清 cookie）：无论成败一律回登录页
      navigate('/login', { replace: true })
    }
  }

  const avatarLetter = user.username.trim().slice(0, 1) || 'U'

  return (
    <AntLayout className="app-shell">
      <Sider
        className="app-sider"
        theme="light"
        width={232}
        collapsedWidth={68}
        collapsible
        collapsed={collapsed}
        trigger={null}
      >
        <div
          className={`app-brand${collapsed ? ' app-brand--collapsed' : ''}`}
          onClick={() => navigate('/')}
        >
          <span className="app-brand-mark">
            <BrandMark />
          </span>
          {!collapsed && (
            <div className="app-brand-text">
              <span className="app-brand-title">影视智能标签平台</span>
              <span className="app-brand-sub">AI Tagging Studio</span>
            </div>
          )}
        </div>
        <div className="app-sider-menu-wrap">
          <Menu
            theme="light"
            mode="inline"
            inlineCollapsed={collapsed}
            items={items}
            selectedKeys={[selectedKey]}
            onClick={(info) => navigate(info.key)}
          />
        </div>
        <div className={`app-sider-footer${collapsed ? ' app-sider-footer--collapsed' : ''}`}>
          <button
            type="button"
            className="app-sider-toggle"
            aria-label={collapsed ? '展开导航栏' : '收起导航栏'}
            title={collapsed ? '展开导航栏' : '收起导航栏'}
            onClick={() => setCollapsed((v) => !v)}
          >
            <SidebarCollapseIcon collapsed={collapsed} />
          </button>
        </div>
      </Sider>
      <AntLayout style={{ minWidth: 0, background: 'transparent' }}>
        <Header className="app-header">
          <div className="app-header-context">
            <span className="app-header-section">{resolveContextLabel(location.pathname)}</span>
          </div>
          <div className="app-header-user">
            <div className="app-user-chip">
              <span className="app-user-avatar" aria-hidden="true">
                {avatarLetter}
              </span>
              <span className="app-user-name">{user.username}</span>
              <span className="app-user-role">{ROLE_LABELS[user.role] ?? user.role}</span>
            </div>
            <Button
              type="text"
              size="small"
              icon={<LogoutIcon />}
              onClick={handleLogout}
              style={{ color: 'var(--ink-secondary)' }}
            >
              登出
            </Button>
          </div>
        </Header>
        <Content className="app-content">
          <div className="app-container">
            {/* 必须显式转发登录态：react-router v7 的 Outlet 无条件以传入
                context（缺省 undefined）包 Provider，裸 <Outlet /> 会把
                RequireAuth 下发的 context 重置——下游 AdminRoute 的
                useOutletContext 将解构失败（v6 可穿透继承，v7 不行） */}
            <Outlet context={{ user }} />
          </div>
        </Content>
      </AntLayout>
    </AntLayout>
  )
}
