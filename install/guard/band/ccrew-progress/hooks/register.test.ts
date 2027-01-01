import { expect, mock, test } from 'claude-code/testing'

const ROWS = [
  '2/5 · 40% · ~9m → 14:32',
  '✅ Read todo.py',
  '🔄 Test todo.py   ~2m  14:25',
  '💤 Paused step    ~1m',
  '⏳ Docs           ~3m  14:28',
]

const band = (props = {}, bodyColumns = 80) =>
  ({
    plugin: 'ccrew-progress',
    component: 'AbovePrompt',
    surface: 'terminal',
    props: {
      hasSurvey: false,
      isCollapsed: false,
      isWorking: false,
      maxRows: 20,
      bodyColumns,
      scroll: { offset: 0, bodyRows: 19 },
      view: {},
      ...props,
    },
  }) as const

/** What stands beneath the plugin: a clock, a session, and a todo.py that answers what `world` holds. */
const engine = (on, start = {}) => {
  const clock = mock.clock(on)
  const world = { view: 'band', rows: ROWS.join('\n') + '\n', every: 60, exitCode: 0, isStartable: true, takesMs: 0, ...start }
  const runs = { all: [], active: 0, most: 0 }
  const rowRuns = () => runs.all.filter(run => run.argv.includes('rows'))

  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.end', (_, e) => ({ sessionId: e.sessionId }))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('tool.call', () => ({ result: {} }))
  on('session.id', () => ({ value: 'session-1' }))
  on('process.run', async (_, e) => {
    const argv = [...e.argv]
    runs.all.push({ argv, init: e.init, at: clock.now() })
    if (!world.isStartable) throw new Error('cannot start')
    runs.active += 1
    runs.most = Math.max(runs.most, runs.active)
    if (world.takesMs) await clock.sleep(world.takesMs)
    runs.active -= 1
    const rows = world.rows.trim() ? JSON.stringify({ view: world.view, text: world.rows }) + '\n' : ''
    const stdout = argv.includes('settings') ? JSON.stringify({ every: world.every, note: false }) : rows

    return { value: { exitCode: world.exitCode, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })

  return { clock, world, runs, rowRuns }
}

const start = $ => $.session.start({ cwd: '/work', surface: 'terminal', isInteractive: true })

const texts = async ui => (await ui.findAll({ type: 'Text' })).map(row => row.text)

/** Starts the session, mounts the band, and lets the first refresh finish. */
const show = async ($, clock, props = {}) => {
  await start($)
  const ui = await $.ui.mount(band(props))
  await clock.advance(0)

  return ui
}

test('only the rows are drawn, the running one bold and the waiting one dim', async ($, on) => {
  const { clock } = engine(on)
  const ui = await show($, clock)

  const rows = await ui.findAll({ type: 'Text' })
  expect(rows.map(row => row.text)).toEqual(ROWS)
  expect(rows.map(row => [row.props.bold, row.props.dimColor])).toEqual([
    [false, false],
    [false, false],
    [true, false],
    [false, false],
    [false, true],
  ])
})

test('todo.py is run by argument list with the session, the width, and a time limit', async ($, on) => {
  const { clock, runs, rowRuns } = engine(on)
  await show($, clock)

  const [run] = rowRuns()
  expect(run.argv.slice(0, 2)).toEqual(['python3', '-I'])
  expect(run.argv[2]).toContain('/../../todo.py')
  expect(run.argv.slice(3)).toEqual(['rows', '--json', '--max-rows', '17', '--session', 'session-1']) // three rows are the sentence's
  expect(run.init.env).toEqual({ COLUMNS: '80' })
  expect(run.init.timeoutMs).toBe(5000)
  expect(runs.all[0].argv.slice(3)).toEqual(['settings', '--json', '--session', 'session-1'])
})

const TABLE = [
  '| # | Langkah | Sisa | Selesai | Status |',
  '|---|---|---|---|---|',
  '| 1 | Baca | 0m/1m | 12:21 | ✅ |',
  '| 2 | Tulis | ~3m/4m | 12:25 | 🔄 |',
  '| | **✅ 1 · 🔄 1 · 50%** | **~3m/5m** | **12:25** | 🔄 |',
].join('\n')

test('a table is one Markdown element and nothing else', async ($, on) => {
  const { clock } = engine(on, { view: 'table', rows: `${TABLE}\n` })
  const ui = await show($, clock)

  expect(await texts(ui)).toEqual([])
  expect((await ui.find({ type: 'Markdown' })).text).toBe(TABLE)
})

test('band lines stop at the rows the band may take', async ($, on) => {
  const { clock } = engine(on, { rows: 'a\nb\nc\nd\ne' })
  const ui = await show($, clock, { maxRows: 3 })

  expect(await texts(ui)).toEqual(['a', 'b', 'c'])
})

test('an answer that is not JSON draws nothing', async ($, on) => {
  const { clock, world } = engine(on)
  const ui = await show($, clock)
  world.view = undefined
  world.rows = ''
  await clock.advance(60_000)

  expect(await texts(ui)).toEqual([])
})

test('an empty answer draws nothing of the mod', async ($, on) => {
  const { clock } = engine(on, { rows: '\n' })
  const ui = await show($, clock)

  expect(await texts(ui)).toEqual([])
})

test('a failing command draws nothing, after trying the other interpreter', async ($, on) => {
  const { clock, runs } = engine(on, { exitCode: 2 })
  const ui = await show($, clock)

  expect(await texts(ui)).toEqual([])
  expect(runs.all.map(run => run.argv[0])).toContain('python')
})

test('a command that cannot start draws nothing', async ($, on) => {
  const { clock } = engine(on, { isStartable: false })
  const ui = await show($, clock)

  expect(await texts(ui)).toEqual([])
})

test('rows go away when a later answer fails', async ($, on) => {
  const { clock, world } = engine(on)
  const ui = await show($, clock)
  expect((await ui.findAll({ type: 'Text' })).length).toBe(ROWS.length)

  world.exitCode = 1
  await clock.advance(60_000)

  expect(await texts(ui)).toEqual([])
})

test('a survey keeps the band', async ($, on) => {
  const { clock } = engine(on)
  const ui = await show($, clock, { hasSurvey: true })

  expect(await texts(ui)).toEqual([])
})

test("an agent's view shows nothing of the main list", async ($, on) => {
  const { clock } = engine(on)
  const ui = await show($, clock, { view: { agentId: 'agent-1' } })

  expect(await texts(ui)).toEqual([])
})

test('nothing runs in a session that never draws the band', async ($, on) => {
  const { clock, runs } = engine(on)
  await start($)
  await $.tool.call({ tool: 'Bash', command: 'ls' })
  await clock.advance(600_000)

  expect(runs.all.length).toBe(0)
})

test('one run at a time: requests during a run become one more', async ($, on) => {
  const { clock, runs, rowRuns } = engine(on, { takesMs: 3000 })
  await show($, clock)
  for (let call = 0; call < 5; call += 1) await $.tool.call({ tool: 'Bash', command: 'ls' })
  await clock.advance(30_000)

  expect(runs.most).toBe(1)
  expect(rowRuns().length).toBe(2)
})

test('refreshes are at least one second apart', async ($, on) => {
  const { clock, rowRuns } = engine(on)
  await show($, clock)
  for (let step = 0; step < 10; step += 1) {
    await $.tool.call({ tool: 'Bash', command: 'ls' })
    await clock.advance(100)
  }
  await clock.advance(1000)

  const times = rowRuns().map(run => run.at)
  expect(times.length).toBe(2)
  expect(times[1] - times[0]).toBe(1000)
})

test('the timer runs every minute, and every interval when that is shorter', async ($, on) => {
  const { clock, world, rowRuns } = engine(on)
  await show($, clock)
  await clock.advance(59_000)
  expect(rowRuns().length).toBe(1)
  await clock.advance(1000)
  expect(rowRuns().length).toBe(2)

  world.every = 10
  await $.turn.start({ text: 'work', turnId: 'turn-1' })
  await clock.advance(1000)
  const before = rowRuns().length
  await clock.advance(30_000)

  expect(rowRuns().length - before).toBe(3)
})

test('updates off or a long interval keep one check a minute', async ($, on) => {
  const { clock, rowRuns } = engine(on, { every: 0, rows: '' })
  await show($, clock)
  await clock.advance(180_000)

  expect(rowRuns().length).toBe(4)
})

test('a new width or height is passed on', async ($, on) => {
  const { clock, rowRuns } = engine(on)
  await show($, clock)
  await clock.advance(2000)
  await $.ui.mount(band({}, 120))
  await clock.advance(0)
  expect(rowRuns().at(-1).init.env).toEqual({ COLUMNS: '120' })

  await clock.advance(2000)
  await $.ui.mount(band({ maxRows: 9 }, 120))
  await clock.advance(0)
  expect(rowRuns().at(-1).argv).toContain('7')
})

test('the end of a session drops its rows', async ($, on) => {
  const { clock } = engine(on)
  const ui = await show($, clock)
  await $.session.end({ reason: 'clear', sessionId: 'session-1', cwd: '/work' })

  expect(await texts(ui)).toEqual([])
})
