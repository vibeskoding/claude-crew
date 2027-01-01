// The band above the prompt: what `todo.py rows --json` answers, refreshed on its own.
// The mod holds no estimate logic; `todo.py` (two folders above this plugin) decides what the rows say.
// One process at a time, at most one refresh per second, and nothing runs before a band has been drawn.

const MIN_GAP_MS = 1000
const LONGEST_PERIOD_S = 60
const RUN_TIMEOUT_MS = 5000
const INTERPRETERS = ['python3', 'python']

const NOTHING = { lines: [], table: '' }

/**
 * `{view, text}` as the lines drawn as text or the table drawn as Markdown. Throws for an answer that is none, such as
 * the empty one without a list.
 */
const parseRows = answer => {
  const { view, text } = JSON.parse(answer)
  if (view === 'table') return { lines: [], table: text.trim() }

  return { lines: text.split('\n').filter(line => line.trim()), table: '' }
}

/**
 * Keeps the rows current. `io` is the session's engine calls and `size` the band's `columns` and `maxRows`, 0 columns
 * until a surface has drawn it. The timer runs every minute, or every interval when that is shorter.
 */
const createRefresher = (io, size) => {
  let content = NOTHING
  let interpreter = null
  let ticker = null
  let periodMs = 0
  let needsPeriod = true
  let isQueued = false
  let isRunning = false
  let isStale = false
  let lastStart = -Infinity

  /** The output of `todo.py ARGS`, or '' when no interpreter runs it. */
  const ask = async args => {
    for (const name of interpreter ? [interpreter] : INTERPRETERS) {
      try {
        const answer = await io.python(name, args, size().columns)
        if (answer.exitCode === 0) {
          interpreter = name
          return answer.stdout
        }
      } catch {
        // it cannot start or took too long: try the next one
      }
    }

    return ''
  }

  const show = next => {
    if (JSON.stringify(next) === JSON.stringify(content)) return
    content = next
    io.redraw()
  }

  const schedule = seconds => {
    const next = Math.min(seconds > 0 ? seconds : LONGEST_PERIOD_S, LONGEST_PERIOD_S) * 1000
    if (next === periodMs) return
    ticker?.cancel()
    periodMs = next
    ticker = io.every(periodMs, poke)
  }

  const readPeriod = async () => {
    let seconds = 0
    try {
      seconds = Number(JSON.parse(await ask(['every', '--json'])).value)
    } catch {
      // no answer: keep the longest period
    }
    schedule(seconds)
  }

  const run = async () => {
    isQueued = false
    isRunning = true
    isStale = false
    try {
      lastStart = await io.now()
      if (needsPeriod) {
        needsPeriod = false
        await readPeriod()
      }
      const session = await io.session()
      show(parseRows(await ask(['rows', '--json', '--max-rows', String(size().maxRows), '--session', session])))
    } catch {
      show(NOTHING)
    } finally {
      isRunning = false
    }
    if (isStale) poke()
  }

  /** Asks for a refresh; requests that arrive close together become one. */
  const poke = () => {
    if (!size().columns) return
    if (isRunning) {
      isStale = true
      return
    }
    if (isQueued) return
    isQueued = true
    io.now()
      .then(now => io.after(Math.max(0, lastStart + MIN_GAP_MS - now), run))
      .catch(() => {
        isQueued = false
      })
  }

  schedule(LONGEST_PERIOD_S)

  return {
    poke,
    clear: () => show(NOTHING),
    content: () => content,
    /** A turn starts or ends: the interval may have changed since the last one. */
    turnBoundary: () => {
      needsPeriod = true
      poke()
    },
  }
}

export const register = on => {
  let size = { columns: 0, maxRows: 0 }
  let band = null

  on('session.start', ($, e, next) => {
    band = createRefresher(
      {
        python: (name, args, width) =>
          $.process.run([name, '-I', `${$.plugin.root}/../../todo.py`, ...args], {
            env: { COLUMNS: String(width) },
            timeoutMs: RUN_TIMEOUT_MS,
          }),
        now: () => $.clock.now(),
        after: (ms, fn) => $.clock.after(ms, fn),
        every: (ms, fn) => $.clock.every(ms, fn),
        session: () => $.session.id(),
        redraw: () => $.ui.invalidate('ui.render'),
      },
      () => size,
    )
    band.poke()

    return next(e)
  })

  // /clear and /resume change the session: its rows go at once, the next refresh reads the new one.
  on('session.end', ($, e, next) => {
    band?.clear()

    return next(e)
  })

  on('turn.start', ($, e, next) => {
    if (e.agentId === undefined) band?.turnBoundary()

    return next(e)
  })

  on('turn.complete', ($, e, next) => {
    if (e.agentId === undefined) band?.turnBoundary()

    return next(e)
  })

  // The Stop settings hook pauses the clock: read the rows after it ran.
  on('classic.Stop', async ($, e, next) => {
    const result = await next(e)
    band?.poke()

    return result
  })

  on('tool.call', async ($, e, next) => {
    const result = await next(e)
    band?.poke()

    return result
  })

  on('ui.render', { component: 'AbovePrompt' }, ($, e, next) => {
    const { bodyColumns: columns, maxRows, hasSurvey, view } = e.props
    if (columns !== size.columns || maxRows !== size.maxRows) {
      size = { columns, maxRows }
      band?.poke()
    }
    const { lines, table } = band?.content() ?? NOTHING
    if (hasSurvey || view.agentId !== undefined || (lines.length === 0 && !table)) return next(e)
    const { Box, Markdown, Text } = $.ui.resolve(e)
    const style = line => ({ bold: line.startsWith('🔄'), dimColor: line.startsWith('⏳'), wrap: 'truncate-end' })

    return h(
      Box,
      { flexDirection: 'column' },
      ...lines.slice(0, maxRows).map(line => h(Text, style(line), line)),
      ...(table ? [h(Markdown, { text: table })] : []),
    )
  })
}
