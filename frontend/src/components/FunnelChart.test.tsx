// 漏斗图契约：六环节标签/保留÷上游计数/相邻比率、零数量占位、
// null 比率「暂无」（None≠0）；图下补非相邻分母两率。
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import FunnelChart from './FunnelChart'
import type { JudgeFunnel } from '../api/evalOpen'

const FUNNEL: JudgeFunnel = {
  raw: 555, merged: 327, verdicts: 321, judge_passed: 280, rank_kept: 56, final: 0,
  merge_keep_rate: 327 / 555, judge_coverage: 321 / 327, judge_pass_rate: 280 / 327,
  judge_pass_rate_scored: 280 / 321, rank_keep_rate: 56 / 280, dir_mount_rate: 0,
  final_keep_rate: 0,
}

describe('FunnelChart 生产漏斗图', () => {
  it('先聚类再送评，覆盖率、评分通过率和判重保留率使用各自的分母', () => {
    render(<FunnelChart funnel={{
      ...FUNNEL, cluster_before_judge: true, cluster_kept: 200, cluster_keep_rate: 200 / 327,
      stage1_merged: 254, stage1_kept: 127, stage1_cluster_keep_rate: 0.5,
      verdicts: 180, judge_passed: 135, judge_coverage: 0.9, judge_pass_rate: 0.675,
      judge_pass_rate_scored: 0.75, semantic_dedup_kept: 108, semantic_dedup_keep_rate: 0.8,
    }} />)
    expect(screen.getByRole('img', {
      name: /合并保留 327 → 聚类后送评 200 → Judge 返回 180 → Judge 通过 135 → 语义判重后保留 108/,
    })).toBeInTheDocument()
    for (const ratio of ['200 / 327', '180 / 200', '135 / 180', '108 / 135']) {
      expect(screen.getByText(ratio)).toBeInTheDocument()
    }
    expect(screen.getByText(/一阶段聚类保留率 50.0%（127\/254） · Judge 通过率（按送评候选）67.5%/)).toBeInTheDocument()
  })

  it('六环节标签 + 保留/上游计数 + 相邻比率 + 非相邻分母脚注', () => {
    render(<FunnelChart funnel={FUNNEL} />)
    expect(screen.getByRole('img', { name: /生产数量漏斗：原始生成 555/ })).toBeInTheDocument()
    for (const label of ['原始生成', '合并保留', 'Judge 返回', 'Judge 通过', '排序配额保留', '最终生产保留']) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
    expect(screen.getByText('327 / 555')).toBeInTheDocument()
    expect(screen.getByText('0 / 56')).toBeInTheDocument()
    expect(screen.getByText('58.9% · 合并保留率')).toBeInTheDocument()
    expect(screen.getByText('98.2% · 返回覆盖率')).toBeInTheDocument()
    expect(screen.getByText('87.2% · 按已评分候选')).toBeInTheDocument()
    expect(screen.getByText('20.0% · 配额保留率')).toBeInTheDocument()
    expect(screen.getByText('0.0% · 挂载成功率')).toBeInTheDocument()
    expect(screen.getByText(/Judge 通过率（按合并候选）85\.6% · 最终生产保留率 0\.0%（0\/555）/)).toBeInTheDocument()
  })

  it('以聚类后的候选数计算配额保留率', () => {
    const funnel = { ...FUNNEL, cluster_kept: 140, cluster_keep_rate: 0.5, rank_keep_rate: 0.4 }
    render(<FunnelChart funnel={funnel} />)
    expect(screen.getByText('聚类后保留')).toBeInTheDocument()
    expect(screen.getByText('140 / 280')).toBeInTheDocument()
    expect(screen.getByText('56 / 140')).toBeInTheDocument()
    expect(screen.getByText('40.0% · 配额保留率')).toBeInTheDocument()
  })

  it('单列语义判重并按判重后的数量计算配额保留率', () => {
    render(<FunnelChart funnel={{
      ...FUNNEL, cluster_kept: 140, cluster_keep_rate: 0.5, semantic_dedup_kept: 112,
      semantic_dedup_keep_rate: 0.8, rank_keep_rate: 0.5,
    }} />)
    expect(screen.getByText('语义判重后保留')).toBeInTheDocument()
    expect(screen.getByText('112 / 140')).toBeInTheDocument()
    expect(screen.getByText('80.0% · 判重保留率')).toBeInTheDocument()
    expect(screen.getByText('56 / 112')).toBeInTheDocument()
    expect(screen.getByText('50.0% · 配额保留率')).toBeInTheDocument()
  })

  it('全零漏斗：比率「暂无」，不出现 NaN', () => {
    const zero: JudgeFunnel = {
      raw: 0, merged: 0, verdicts: 0, judge_passed: 0, rank_kept: 0, final: 0,
      merge_keep_rate: null, judge_coverage: null, judge_pass_rate: null,
      judge_pass_rate_scored: null, rank_keep_rate: null, dir_mount_rate: null,
      final_keep_rate: null,
    }
    render(<FunnelChart funnel={zero} />)
    expect(screen.getAllByText(/^暂无 ·/)).toHaveLength(5)
    expect(screen.getByText(/最终生产保留率 暂无（0\/0）/)).toBeInTheDocument()
    expect(screen.queryByText(/NaN/)).not.toBeInTheDocument()
  })

  it('每行梯形反映上一环节到本环节的收缩，首行与 100% 保留行为等宽矩形', () => {
    const { container } = render(
      <FunnelChart
        funnel={{
          raw: 40,
          merged: 31,
          verdicts: 31,
          judge_passed: 18,
          rank_kept: 6,
          final: 6,
          merge_keep_rate: 31 / 40,
          judge_coverage: 1,
          judge_pass_rate: 18 / 31,
          judge_pass_rate_scored: 18 / 31,
          rank_keep_rate: 6 / 18,
          dir_mount_rate: 1,
          final_keep_rate: 6 / 40,
        }}
      />,
    )
    const widths = Array.from(container.querySelectorAll('polygon')).map((poly) => {
      const pts = (poly.getAttribute('points') || '')
        .trim()
        .split(/\s+/)
        .map((p) => Number(p.split(',')[0]))
      return [pts[1] - pts[0], pts[2] - pts[3]]
    })
    // 0: 原始生成(40→40 矩形)  1: 送审(40→31 梯形)  2: 返回(31→31 矩形)
    expect(widths[0][0]).toBeCloseTo(widths[0][1])
    expect(widths[1][0]).toBeCloseTo(widths[0][1])
    expect(widths[1][1]).toBeLessThan(widths[1][0])
    expect(widths[2][0]).toBeCloseTo(widths[1][1])
    expect(widths[2][0]).toBeCloseTo(widths[2][1])
    // 5: 最终生产保留(6→6 矩形)
    expect(widths[5][0]).toBeCloseTo(widths[5][1])
  })
})
