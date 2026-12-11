import type { ThemeConfig } from 'antd'

/**
 * 全局 Ant Design v6 主题配置：现代轻盈 Studio 风格（低饱和靛蓝主色 + 柔和中性灰层次）。
 * 统一圆角、阴影、表格表头、折叠面板、深色侧栏菜单与语义色，消除原默认样式的厚重与割裂感。
 */
export const appTheme: ThemeConfig = {
  token: {
    colorPrimary: '#3B5BDB',
    colorInfo: '#3B5BDB',
    colorSuccess: '#16A34A',
    colorWarning: '#D97706',
    colorError: '#DC2626',

    colorBgLayout: '#EDF2F8',
    colorBgContainer: '#FFFFFF',
    colorBgElevated: '#FFFFFF',
    colorBorder: '#E5E7EB',
    colorBorderSecondary: '#EEF0F4',

    colorText: '#111827',
    colorTextSecondary: '#4B5563',
    colorTextTertiary: '#6B7280',
    colorTextQuaternary: '#9CA3AF',

    borderRadius: 8,
    borderRadiusLG: 12,
    borderRadiusSM: 6,
    borderRadiusXS: 4,

    fontFamily:
      "'Inter', -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Segoe UI', sans-serif",
    fontFamilyCode:
      "'JetBrains Mono', 'Cascadia Code', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
    fontSize: 14,
    lineHeight: 1.55,
    controlHeight: 34,
    controlHeightSM: 28,
    controlHeightLG: 40,

    boxShadow:
      '0 1px 2px rgba(15, 23, 42, 0.04), 0 4px 12px rgba(15, 23, 42, 0.04)',
    boxShadowSecondary:
      '0 4px 16px rgba(15, 23, 42, 0.08), 0 1px 3px rgba(15, 23, 42, 0.04)',
  },
  components: {
    Layout: {
      bodyBg: '#EDF2F8',
      headerBg: 'rgba(248, 250, 253, 0.94)',
      headerHeight: 56,
      headerPadding: '0 24px',
      siderBg: '#17243A',
    },
    Menu: {
      darkItemBg: 'transparent',
      darkSubMenuItemBg: '#17243A',
      darkPopupBg: '#20314D',
      darkItemColor: '#CED9EA',
      darkItemHoverColor: '#FFFFFF',
      darkItemHoverBg: '#223653',
      darkItemSelectedColor: '#FFFFFF',
      darkItemSelectedBg: '#304A78',
      darkGroupTitleColor: '#A0B2CB',
      itemBorderRadius: 8,
      itemHeight: 38,
      itemMarginInline: 10,
      itemMarginBlock: 2,
      groupTitleFontSize: 11,
      activeBarBorderWidth: 0,
    },
    Card: {
      headerBg: 'transparent',
      headerFontSize: 15,
      headerHeight: 48,
      paddingLG: 20,
      borderRadiusLG: 12,
      colorBorderSecondary: '#EEF0F4',
    },
    Table: {
      headerBg: '#F1F5FA',
      headerColor: '#4B5563',
      headerSplitColor: 'transparent',
      headerBorderRadius: 8,
      borderColor: '#EEF0F4',
      rowHoverBg: '#F8FAFF',
      rowExpandedBg: '#FAFBFD',
      cellPaddingBlock: 11,
      cellPaddingBlockSM: 8,
      cellPaddingInline: 14,
      cellPaddingInlineSM: 12,
      fontSize: 13,
    },
    Collapse: {
      headerBg: '#FFFFFF',
      contentBg: '#FFFFFF',
      colorBorder: '#EAECF0',
      borderRadiusLG: 10,
      headerPadding: '12px 16px',
      contentPadding: '14px 16px',
    },
    Tabs: {
      inkBarColor: '#3B5BDB',
      itemColor: '#6B7280',
      itemHoverColor: '#111827',
      itemSelectedColor: '#3B5BDB',
      horizontalMargin: '0 0 18px 0',
      titleFontSize: 14,
    },
    Button: {
      primaryShadow: '0 1px 2px rgba(59, 91, 219, 0.22)',
      defaultBorderColor: '#E2E6ED',
      defaultShadow: '0 1px 2px rgba(15, 23, 42, 0.03)',
      fontWeight: 500,
    },
    Input: {
      hoverBorderColor: '#93A8F4',
      activeBorderColor: '#3B5BDB',
      activeShadow: '0 0 0 3px rgba(59, 91, 219, 0.1)',
    },
    Select: {
      hoverBorderColor: '#93A8F4',
      activeBorderColor: '#3B5BDB',
      activeOutlineColor: 'rgba(59, 91, 219, 0.1)',
      optionSelectedBg: '#EEF2FF',
      optionSelectedColor: '#3B5BDB',
    },
    Tag: {
      borderRadiusSM: 6,
      defaultBg: '#F3F4F6',
      defaultColor: '#374151',
    },
    Descriptions: {
      labelBg: '#F9FAFB',
      colorSplit: '#EEF0F4',
      contentColor: '#111827',
      labelColor: '#6B7280',
    },
    Drawer: {
      paddingLG: 22,
    },
    Modal: {
      borderRadiusLG: 14,
      titleFontSize: 16,
      contentBg: '#FFFFFF',
      headerBg: '#FFFFFF',
      footerBg: '#FFFFFF',
    },
    Alert: {
      borderRadiusLG: 10,
    },
    Statistic: {
      titleFontSize: 12,
      contentFontSize: 24,
    },
    Progress: {
      defaultColor: '#3B5BDB',
      remainingColor: '#EEF0F4',
    },
  },
}
