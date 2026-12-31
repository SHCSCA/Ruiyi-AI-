import test from 'node:test'
import assert from 'node:assert/strict'
import {changeText, dailyPlot, deltaText, money} from './dailyTrendPlot.ts'

function series(prices) {
  return prices.map((cpc, i) => ({
    day: new Date(Date.UTC(2026, 11, 15 + i)).toISOString().slice(0, 10),
    clicks: cpc === null ? 0 : 1,
    spend: cpc ?? 0, cpc, in_attribution_window: i >= 23,
  }))
}

test('CPC and area have a real break on each undefined date, leaving isolated markers', () => {
  const days = series([1.2, 1.5, null, 1.6, null, 2.1, 2.9])
  const {curves, points} = dailyPlot(days, 1.75, 460)
  assert.equal(curves.length, 2)
  assert.equal(points[2].y, null)
  assert.equal(points[4].y, null)
  assert.notEqual(points[3].y, null)
  for (const [i, at] of [0, 5].entries()) {
    assert.ok(curves[i].line.startsWith('M' + points[at].x + ' '))
    assert.ok(curves[i].line.endsWith(',' + points[at + 1].x + ' ' + points[at + 1].y))
    assert.ok(curves[i].area.startsWith(curves[i].line + ' L'))
    assert.equal(curves[i].line.match(/ C/g)?.length, 1)
  }
  assert.equal(dailyPlot([days[0], days[3]], 1, 300).curves.length, 0)
})

test('paid filtering preserves null and actual zero values in the full 30-day calendar', () => {
  const days = series(new Array(30).fill(null))
  Object.assign(days[2], {spend: 0, clicks: 1, cpc: 0})
  Object.assign(days[12], {spend: null, clicks: null, cpc: null})
  Object.assign(days[18], {spend: 7.21, clicks: 0, cpc: 0})
  Object.assign(days[27], {spend: 2.03, clicks: 2, cpc: 1.015})
  const {points, paid, initial, recentX, left, step, averageY} = dailyPlot(days, null, 320)
  assert.deepEqual(paid.map(r => r.index), [18, 27])
  assert.equal(points.length, 30)
  assert.equal(initial, 27)
  assert.equal(points[2].cpc, 0)
  assert.equal(points[12].spend, null)
  assert.equal(points[12].clicks, null)
  assert.equal(points[18].cpc, null)
  assert.equal(points[27].cpc, 1.015)
  assert.equal(points[18].y, null)
  assert.equal(averageY, null)
  assert.ok(Math.abs(recentX - (left + 23 * step)) < 1e-7)
  assert.equal(days[18].cpc, 0)
})

test('empty sequences have no fabricated price, bars or paths', () => {
  for (const days of [[], series([null]), series(Array(30).fill(null))]) {
    const plot = dailyPlot(days, null, 300)
    assert.equal(plot.paid.length, 0)
    assert.equal(plot.curves.length, 0)
    assert.equal(plot.averageY, null)
    assert.equal(plot.initial, Math.max(0, days.length - 1))
    assert.ok(Number.isFinite(plot.step))
  }
})

test('the average and all marks stay in bounds, including a year change', () => {
  const days = series(Array.from({length:30}, (_, i) => (i + 1) * 2))
  for (const width of [255, 294, 320, 460, 600]) {
    const p = dailyPlot(days, 120, width)
    assert.equal(p.grid.length, 3)
    assert.equal(p.curves.length, 1)
    assert.ok(p.averageY >= p.top && p.averageY <= p.bottom)
    assert.ok(p.points.every(r => r.x >= p.left && r.x <= p.right && r.y >= p.top && r.y <= p.bottom))
    assert.ok(p.points.every(r => r.bar >= p.top && r.bar <= p.bottom))
    assert.ok(p.barWidth < p.step)
    assert.ok(p.left >= 0 && p.right < width && p.right > p.left)
  }
})

test('price changes retain the backend percentage and currency changes are absolute dollars', () => {
  assert.equal(changeText(1.55, 1.70, 9.68), '较初期 +$0.15 (+9.68%)')
  assert.equal(changeText(2.25, 2.25, 0), '较初期持平')
  assert.equal(changeText(0, 1.55, null), '较初期 +$1.55')
  assert.equal(money(null), '—')
  assert.equal(money(0), '$0.00')
  assert.equal(deltaText(null, 1.5), '—')
  assert.equal(deltaText(1.5, null), '—')
  assert.equal(deltaText(1.5, 1.55), '−$0.05')
  assert.equal(deltaText(1.005, 1), '+$0.01')
})
