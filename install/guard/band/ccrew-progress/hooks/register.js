// The panel above the prompt: what `todo.py rows --json` answers, refreshed on its own, under one sentence on what Claude
// is doing (narrator.js). Hidden by the person, one line of it stays under the prompt.
// The mod holds no estimate logic; `todo.py` (two folders above this plugin) decides what the rows say.
// One process at a time, at most one refresh per second, and nothing runs before a panel has been drawn.

import { RULES, SENTENCE_CHARS, createNarrator } from './narrator.js'

const MIN_GAP_MS = 1000
const LONGEST_PERIOD_S = 60
const RUN_TIMEOUT_MS = 5000
const ANSWER_TIMEOUT_MS = 20_000
const ANSWER_TOKENS = 120
const INTERPRETERS = ['python3', 'python']
const TAG = ' ccrew '

const NOTHING = { lines: [], table: '', headline: '', running: [] }

/** The rows that the longest sentence takes. */
const sentenceRows = columns => Math.ceil((TAG.length + 1 + SENTENCE_CHARS) / columns)

/**
 * `{view, text, line, running}` as the lines drawn as text or the table drawn as Markdown, the headline, and the running
 * steps. Throws for an answer that is none, such as the empty one without a list.
 */
const parseRows = answer => {
  const { view, text, line: headline = '', running = [] } = JSON.parse(answer)
  if (view === 'table') return { lines: [], table: text.trim(), headline, running }

  return { lines: text.split('\n').filter(line => line.trim()), table: '', headline, running }
}

/**
 * Keeps the rows current. `io` is the session's engine calls and `size` the panel's `columns` and `maxRows`, 0 columns
 * until a surface has drawn it. The timer runs every minute, or every interval when that is shorter.
 */
const createRefresher = (io, size, changed) => {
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
    changed()
  }

  const schedule = seconds => {
    const next = Math.min(seconds > 0 ? seconds : LONGEST_PERIOD_S, LONGEST_PERIOD_S) * 1000
    if (next === periodMs) return
    ticker?.cancel()
    periodMs = next
    ticker = io.every(periodMs, poke)
  }

  /** `{every, note}`: the seconds between updates, 0 for off, and whether a sentence is wanted. Off until it is drawn. */
  const settings = async () => {
    try {
      if (!size().columns) return { every: 0, note: false }
      const { every, note } = JSON.parse(await ask(['settings', '--json', '--session', await io.session()]))

      return { every: Number(every) || 0, note: note === true }
    } catch {
      return { every: 0, note: false }
    }
  }

  const run = async () => {
    isQueued = false
    isRunning = true
    isStale = false
    try {
      lastStart = await io.now()
      if (needsPeriod) {
        needsPeriod = false
        schedule((await settings()).every)
      }
      const session = await io.session()
      const { columns, maxRows } = size()
      const room = Math.max(1, maxRows - sentenceRows(columns))
      show(parseRows(await ask(['rows', '--json', '--max-rows', String(room), '--session', session])))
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
    settings,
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
  let isCollapsed = false
  let pinned
  let band = null
  let narrator = null
  let setStatus = () => {}

  /** Under the prompt: one line while the person has hidden the panel, nothing otherwise. */
  const pin = () => {
    const parts = [band?.content().headline, narrator?.sentence()].filter(Boolean)
    const text = isCollapsed && parts.length ? parts.join(' · ') : undefined
    if (text === pinned) return
    pinned = text
    setStatus(text)
  }

  on('session.start', ($, e, next) => {
    setStatus = text => $.ui.status(text)
    const changed = () => {
      $.ui.invalidate('ui.render')
      pin()
    }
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
      },
      () => size,
      changed,
    )
    narrator = createNarrator(
      {
        after: (ms, fn) => $.clock.after(ms, fn),
        messages: which => $.session.messages(which),
        agents: () => $.agent.list(),
        settings: () => band.settings(),
        redact: text => $.session.redact(text),
        complete: (prompt, signal) =>
          $.model.complete(
            { model: 'haiku', system: RULES, prompt, maxTokens: ANSWER_TOKENS, effort: 'low', timeoutMs: ANSWER_TIMEOUT_MS },
            { signal },
          ),
      },
      () => band.content().running,
      changed,
    )
    band.poke()

    return next(e)
  })

  // /clear and /resume change the session: its rows go at once, the next refresh reads the new one.
  on('session.end', ($, e, next) => {
    narrator?.reset()
    band?.clear()

    return next(e)
  })

  on('turn.start', ($, e, next) => {
    if (e.agentId === undefined) {
      band?.turnBoundary()
      narrator?.start(e.text)
    }

    return next(e)
  })

  on('turn.complete', ($, e, next) => {
    if (e.agentId === undefined) {
      narrator?.turnOver()
      band?.turnBoundary()
    }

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
    if (isCollapsed !== e.props.isCollapsed) {
      isCollapsed = e.props.isCollapsed
      pin()
    }
    const { lines, table } = band?.content() ?? NOTHING
    const sentence = narrator?.sentence()
    if (hasSurvey || view.agentId !== undefined || !(lines.length || table || sentence)) return next(e)
    const { Box, Markdown, Text } = $.ui.resolve(e)
    const style = line => ({ bold: line.startsWith('🔄'), dimColor: line.startsWith('⏳'), wrap: 'truncate-end' })

    return h(
      Box,
      { flexDirection: 'column' },
      ...(sentence ? [h(Text, {}, h(Text, { inverse: true }, TAG), ` ${sentence}`)] : []),
      ...lines.slice(0, maxRows).map(line => h(Text, style(line), line)),
      ...(table ? [h(Markdown, { text: table })] : []),
    )
  })
}
