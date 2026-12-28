// Advanced Inbox: one Desktop page for everything the advanced plugins used to send to Telegram, a section per
// source (Questions, Skills & memory, Cron, Kanban, Alerts). Questions (from Advanced Clarify) are answered
// with the same choices as the Telegram message; notices are read and cleared. Data and actions go through
// this plugin's backend (dashboard/plugin_api.py at /api/plugins/advanced-inbox/), which answers questions
// through Advanced Clarify's seam: an answer here also edits a Telegram message and carries back to Kanban.
import {
  atom, Badge, Button, EmptyState, ErrorState, GlyphSpinner, host, KANBAN_CARD_AREAS, ListRow, PALETTE_AREA,
  pluginSettingsHref, queryClient, relativeTime, ROUTES_AREA, SegmentedControl, Select, SelectContent, SelectItem,
  SelectTrigger, SelectValue, SIDEBAR_NAV_AREA, SIDEBAR_NAV_PREFS_AREA, Textarea, useMutation, useQuery, useValue
} from '@hermes/plugin-sdk'
import { useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'advanced-inbox'
// Not /inbox: Hermes 1.0 has its own Inbox (finished cron runs) there, and a built-in route wins.
const PATH = '/advanced-inbox'
// Notices change here; questions change in Advanced Clarify.
const EVENTS = [`plugin.${ID}.inbox.changed`, 'plugin.advanced-clarify.questions.changed']
const KEY = [ID, 'inbox']
const POLL_MS = 15_000
const WATCH_MS = 60_000
const SECTIONS = ['all', 'clarify', 'skill-review', 'cron', 'kanban', 'alerts', 'custom']
// Shown before the first answer (or when it fails); the backend's own labels win once it answers.
const SECTION_LABELS = { clarify: 'Questions', 'skill-review': 'Skills & memory', cron: 'Cron', kanban: 'Kanban', alerts: 'Alerts', custom: 'Custom' }
// acl-* class names are kept from the first version of this page (it shipped inside Advanced Clarify).
const POPUPS = [
  { id: 'off', label: 'Off' },
  { id: 'needs-you', label: 'Needs you' },
  { id: 'everything', label: 'Everything' }
]
const HIDE_INBOX_OPTIONS = [
  { id: 'hidden', label: 'Hidden' },
  { id: 'shown', label: 'Shown' }
]
// Page filter (with the section): everything, only unread items and open questions, or only error notices.
const FILTERS = [
  { id: 'any', label: 'Everything' },
  { id: 'unread', label: 'Unread' },
  { id: 'errors', label: 'Errors' }
]
const FILTER_QUERY = { any: '', unread: '&unread=true', errors: '&level=error' }
const LEVEL_BADGE = { success: 'success', warning: 'warn', error: 'destructive' }

// Disk plugins are not scanned by Tailwind: layout lives here, colors come from theme variables only.
const CSS = `
.acl-inbox{height:100%;overflow-y:auto;padding:20px 24px 32px;color:var(--ui-text-primary)}
.acl-inbox-inner{max-width:780px;margin:0 auto;display:flex;flex-direction:column;gap:14px}
.acl-inbox-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.acl-inbox-title{font-size:15px;font-weight:600;margin:0}
.acl-inbox-sub{font-size:12px;color:var(--ui-text-tertiary);flex:1;min-width:120px}
.acl-inbox-bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.acl-inbox-bar-fill{flex:1}
.acl-inbox-bulk{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.acl-inbox-list{display:flex;flex-direction:column}
.acl-item{position:relative;padding:12px 0 12px 22px;border-top:1px solid var(--ui-stroke-secondary);display:flex;flex-direction:column;gap:5px}
.acl-item-select{position:absolute;left:0;top:14px;width:16px;height:16px;accent-color:var(--ui-accent)}
.acl-item:first-child{border-top:none;padding-top:4px}
.acl-item-dot{position:absolute;left:2px;top:19px;width:6px;height:6px;border-radius:50%;background:var(--ui-accent)}
.acl-item:first-child .acl-item-dot{top:11px}
.acl-item[data-read=true] .acl-item-title{font-weight:500;color:var(--ui-text-secondary)}
.acl-item[data-state=acked],.acl-item[data-state=answered],.acl-item[data-state=resolved],.acl-item[data-cleared=true]{opacity:.7}
.acl-item-main{cursor:pointer;display:flex;flex-direction:column;gap:5px;min-width:0}
.acl-item-title{font-size:13px;font-weight:600;line-height:18px;margin:0;overflow-wrap:anywhere}
.acl-item-meta{font-size:11px;color:var(--ui-text-tertiary);display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.acl-item-text{font-size:12px;line-height:18px;color:var(--ui-text-secondary);white-space:pre-wrap;overflow-wrap:anywhere}
.acl-item-text[data-clamp=true]{display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden}
.acl-item-why{font-size:12px;line-height:18px;color:var(--ui-text-secondary)}
.acl-item-why b{font-weight:600;color:var(--ui-text-primary)}
.acl-item-status{font-size:12px;color:var(--ui-text-secondary)}
.acl-actions{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:3px}
.acl-actions-sep{width:1px;align-self:stretch;background:var(--ui-stroke-secondary);margin:0 2px}
.acl-revise{display:flex;flex-direction:column;gap:6px;margin-top:3px}
.acl-revise-row{display:flex;gap:6px;justify-content:flex-end}
.acl-work{display:flex;flex-direction:column;gap:8px;margin-top:3px;padding:10px 12px;border:1px solid var(--ui-stroke-secondary);border-radius:8px;background:var(--ui-bg-secondary)}
.acl-work-row{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.acl-work-label{font-size:12px;color:var(--ui-text-secondary)}
.acl-work-note{font-size:12px;line-height:18px;color:var(--ui-text-secondary)}
.acl-run{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:3px}
.acl-json{display:flex;flex-direction:column;gap:2px;font-size:12px;line-height:18px;color:var(--ui-text-secondary);overflow-wrap:anywhere}
.acl-json .acl-json{padding-left:12px;border-left:1px solid var(--ui-stroke-secondary)}
.acl-json b{font-weight:600;color:var(--ui-text-primary)}
.acl-json-text{white-space:pre-wrap}
.acl-inbox-foot{font-size:11px;color:var(--ui-text-quaternary)}
.acl-panel{border:1px solid var(--ui-stroke-secondary);border-radius:10px;padding:14px 16px;background:var(--ui-bg-secondary)}
.acl-panel .acl-settings{max-width:none}
.acl-settings{display:flex;flex-direction:column;gap:10px;max-width:560px;padding:4px 0}
.acl-settings h3{font-size:13px;font-weight:600;margin:0}
.acl-settings p{font-size:12px;line-height:18px;color:var(--ui-text-secondary);margin:0}
.acl-plugin{display:flex;flex-direction:column;gap:2px;padding-top:6px;border-top:1px solid var(--ui-stroke-secondary)}
.acl-plugin-head{display:flex;align-items:center;gap:8px}
.acl-plugin-name{font-size:12px;font-weight:600;flex:1}
`

const STATE_LINE = {
  snoozed: item => `Snoozed until ${new Date((item.snooze_until || 0) * 1000).toLocaleString()}`,
  acked: () => 'Cleared (acknowledged). Repeats only update it.',
  answered: item => (item.revised ? `Revised: ${item.answer}` : `Answered: ${item.answer}`),
  resolved: item => `Resolved${item.note ? `: ${item.note}` : ''}`
}

// Pop-up choice, shared by the settings page and the watcher; persisted in ctx.storage.
const $popups = atom('needs-you')
// Hide Hermes' built-in Inbox row only when explicitly chosen; persisted in ctx.storage under 'hideBuiltinInbox'.
const $hideInbox = atom(false)
// Set in register(); the Settings page and the in-page panel both call it.
let setHideInbox = () => {}

function ago(seconds) {
  return seconds ? relativeTime(seconds * 1000) : ''
}

// One setting's current value as a short badge. A secret only ever says whether it is set: the backend never
// sends its value.
function settingValue(f) {
  if (f.type === 'secret') return f.set ? 'Set' : 'Not set'
  const v = f.value
  if (v === null || v === undefined || v === '') return 'Not set'
  if (typeof v === 'boolean') return v ? 'On' : 'Off'
  const text = typeof v === 'object' ? JSON.stringify(v) : String(v)
  return text.length > 40 ? `${text.slice(0, 39)}…` : text
}

// Every installed Advanced plugin's settings, built by the backend from each plugin's own config_schema.
// Read only: Edit opens Hermes' own form for that plugin, which validates and stores secrets in .env.
function PluginSettings({ ctx }) {
  const query = useQuery({ queryKey: [ID, 'plugins-settings'], queryFn: () => ctx.rest('/plugins-settings') })
  const s = query.data
  if (query.isError || (s && !s.ok)) {
    return jsx('p', { children: s?.message || 'Plugin settings unavailable for this profile.' })
  }
  if (!s) return jsx('p', { children: 'Loading…' })
  if (!s.plugins.length) return jsx('p', { children: 'No Advanced plugins are enabled in this profile.' })
  return jsxs('div', { children: s.plugins.map(p => jsxs('section', { className: 'acl-plugin', children: [
    jsxs('div', { className: 'acl-plugin-head', children: [
      jsx('span', { className: 'acl-plugin-name', children: p.name }),
      jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => host.navigate(pluginSettingsHref(p.name)),
        children: 'Edit' })
    ] }),
    p.error ? jsx('p', { children: p.error })
      : p.fields.length === 0 ? jsx('p', { children: 'This plugin declares no settings.' })
        : p.fields.map(f => jsx(ListRow, { key: f.key, title: f.label,
          description: f.type === 'secret'
            ? `${f.description ? `${f.description} ` : ''}Stored securely${f.env ? ` (${f.env})` : ''}; change it in Edit.`
            : f.description,
          action: jsx(Badge, { variant: f.type === 'secret' ? 'muted' : undefined, children: settingValue(f) }) }))
  ] }, p.name)) })
}

// ---------------------------------------------------------------------------------------------- JSON notices

// A notice whose whole text is one JSON object or list; anything else is null and shown as it is.
function parseJson(text) {
  if (!/^\s*[[{]/.test(text || '')) return null
  try {
    const value = JSON.parse(text)
    return value && typeof value === 'object' ? value : null
  } catch {
    return null
  }
}

const JSON_ROWS = 100
const JSON_DEPTH = 6
const isBranch = v => v !== null && typeof v === 'object'
const plain = v => (v === null || v === '' ? 'none' : v === true ? 'yes' : v === false ? 'no' : String(v))
const label = k => { const s = k.replace(/_/g, ' ').trim(); return s ? s[0].toUpperCase() + s.slice(1) : k }

// The value as labeled lines, nested ones indented. `rows` limits the first level while the notice is closed.
function JsonView({ value, rows = JSON_ROWS, depth = 0 }) {
  const list = Array.isArray(value)
  const entries = list ? value.map(v => ['', v]) : Object.entries(value)
  if (!entries.length) return jsx('div', { className: 'acl-json', children: 'none' })
  const more = entries.length - rows
  return jsxs('div', { className: 'acl-json', children: [
    ...entries.slice(0, rows).map(([k, v], n) => {
      const name = list ? (isBranch(v) ? `${n + 1}.` : '•') : `${label(k)}:`
      if (!isBranch(v)) return jsxs('div', { className: 'acl-json-text', children: [jsx('b', { children: name }), ` ${plain(v)}`] }, n)
      // Closed, or too deep to indent further: a nested value is one line.
      if (rows < JSON_ROWS || depth >= JSON_DEPTH) {
        const size = Array.isArray(v) ? v.length : Object.keys(v).length
        const flat = Array.isArray(v) && size > 0 && !v.some(isBranch)
        return jsxs('div', { children: [jsx('b', { children: name }),
          flat ? ` ${v.map(plain).join(', ')}` : ` ${size} ${size === 1 ? 'entry' : 'entries'}`] }, n)
      }
      return jsxs('div', { children: [jsx('b', { children: name }), jsx(JsonView, { value: v, depth: depth + 1 })] }, n)
    }),
    more > 0 && jsx('div', { children: `${more} more` }, 'more')
  ] })
}

// ---------------------------------------------------------------------------------------------- Work on it
//
// Every uncleared notice can be worked on. Run in background starts a detached session through the gateway's session
// API (host.requestProfile): no chat opens and nothing navigates; the result opens only when you choose Open result.
// Open in new chat puts the same prompt in a new chat as a draft. The backend builds the prompt from the stored
// notice and keeps one run per notice and count; this page sends only the notice's key and count, a profile and your
// instructions.
const POLL_RUN_MS = 4_000
const REPORT_EVERY = 5   // while nothing changes, tell the backend the run is alive every fifth poll
const SUBMIT_TRIES = 4
const COMPOSER_TRIES = 20
const CAPABILITY = 'durable-admission-v1'
const driving = new Set()    // runs this window follows
const starting = new Set()   // notices this window is starting something for: a double click starts nothing

class Unsupported extends Error {}
class Cancelled extends Error {}
class Unconfirmed extends Error {}
class Elsewhere extends Unsupported {}

const wait = (ctx, ms) => new Promise(resolve => { ctx.setTimeout(resolve, ms) })
const refresh = () => queryClient.invalidateQueries({ queryKey: KEY })
const isOpen = run => run?.state === 'queued' || run?.state === 'running'
const targetOf = route => route.targetProfile || route.profile

// The connection this page's backend is on: '' when the host does not say, null when it cannot be told. Hosts differ in
// whether a plugin's backend follows the open chat or the window, so while those are on different connections it is null.
function connectionHere() {
  const id = host.state?.connectionId?.get?.() || ''
  const chat = host.state?.focusedSessionOwner?.get?.()?.connectionId || ''
  return chat && chat !== id ? null : id
}

// The profiles on that connection only (from the host's credential-free list). The same profile name can exist on another
// machine, and the backend could never read how a run there ended, so another connection is never a fallback.
async function routes() {
  const all = (await host.profileRoutes()) || []
  const id = connectionHere()
  if (id) return all.filter(r => r.connectionId === id)
  return id === '' && new Set(all.map(r => r.connectionId)).size === 1 ? all : []
}

// `bound`: the connection a run was sent over. Its gateway is the only one that knows the run.
async function routeFor(profile, bound = '') {
  if (typeof host.requestProfile !== 'function' || typeof host.profileRoutes !== 'function') {
    throw new Unsupported('This version of Hermes cannot run work in the background.')
  }
  if (connectionHere() === null) {
    throw new Unsupported('The open chat is on another connection than this window. Open a chat on this one first.')
  }
  const mine = (await routes()).filter(r => targetOf(r) === profile)
  const route = mine.find(r => r.mode === 'local') || mine[0]
  if (!route) throw new Unsupported(`No connection to the ${profile} profile.`)
  if (bound && route.connectionId !== bound) throw new Elsewhere('That run was sent over another connection. Use a window on that connection.')
  return route
}

// Keep the route's socket open for the life of the run: the gateway reaps a session its pooled socket minted when
// that socket closes. A host without it just goes without.
async function hold(route) {
  try {
    if (typeof host.retainProfile === 'function') return (await host.retainProfile(route)) || (() => {})
  } catch { /* go without */ }
  return () => {}
}

// Every session and prompt call goes through here, so none can leave out the profile: on a connection that serves
// several profiles the gateway scopes the call by this field.
function ask(route, profile, method, params) {
  if (!profile) throw new Error(`No profile for ${method}.`)
  return host.requestProfile(route, method, { ...params, profile })
}

// The capability list of the gateway that serves this route. runtime.describe takes no params, but Desktop adds
// `profile` to every call for a profile that shares the window's socket, and the gateway refuses that. Only then the
// window's own socket is asked, without a profile: it must be on the route's connection, and it must take a read that
// names the profile (a gateway refuses a profile it does not serve), so another gateway's answer never counts.
async function describe(route, profile) {
  try {
    return await host.requestProfile(route, 'runtime.describe', {})
  } catch (err) {
    const added = err?.data?.reason === 'invalid_params' && err.data.fields?.includes?.('profile')
    const here = host.state?.connectionId?.get?.() === route.connectionId
    const socket = added && here && typeof host.getGateway === 'function' ? host.getGateway() : null
    if (!socket) throw err
    const info = await socket.request('runtime.describe', {})
    await socket.request('session.list', { limit: 1, profile })
    return info
  }
}

// Whether this profile's gateway can run work in the background. A refused or failed check is never support.
async function backgroundRoute(profile, bound) {
  const route = await routeFor(profile, bound)
  let info
  try {
    info = await describe(route, profile)
  } catch (err) {
    throw new Unsupported(`The gateway did not describe its capabilities, so nothing was started (${err?.message || 'no answer'}).`)
  }
  if (!Array.isArray(info?.capabilities) || !info.capabilities.includes(CAPABILITY)) {
    throw new Unsupported('This gateway cannot run work in the background (no durable admission), so nothing was started.')
  }
  return route
}

const report = (ctx, run, body) => ctx.rest('/run-report', { method: 'POST', body: { run, ...body } }).catch(() => null)

// Read the record back right before anything is sent, so a run cancelled while it was starting is never submitted.
// The last check also claims the run for sending: from then on a cancel only asks, and the gateway's receipt decides
// how the run ended. Without the record's answer nothing is sent.
async function stillWanted(ctx, run, claim = false) {
  const now = await report(ctx, run.id, { detail: 'Sending.', ...(claim ? { sending: true } : {}) })
  if (!now?.run) throw new Error('the run record did not answer')
  if (!isOpen(now.run)) throw new Cancelled('Cancelled before it was sent.')
}

// Start one opened run: a hidden session in the profile, then the prompt. The gateway's durable admission keys a
// prompt by session and submission id, so a lost answer is asked again under the same ids and never sends twice.
async function launch(ctx, route, run, plan) {
  const { profile } = run
  let release = await hold(route)
  try {
    await stillWanted(ctx, run)
    const made = await ask(route, profile, 'session.create', { request_id: run.request_id, source: 'tool', hidden: true,
      title: plan.title })
    const sid = made?.session_id
    if (!sid) throw new Error('the gateway did not return a session')
    await stillWanted(ctx, run, true)
    let sent = null
    let lost = null
    for (let n = 0; n < SUBMIT_TRIES && !sent; n++) {
      if (n) await wait(ctx, POLL_RUN_MS * n)
      try {
        sent = await ask(route, profile, 'prompt.submit', { session_id: sid, text: plan.prompt, submission_id: run.submission_id })
      } catch (err) {
        lost = err
      }
    }
    if (!sent?.admission_id) throw new Unconfirmed(lost?.message || 'no answer')
    const where = { session_id: sid, admission_id: sent.admission_id }
    const now = await report(ctx, run.id, { state: 'running', detail: `Sent to ${profile}.`, ...where })
    const asked = now?.run?.cancel_requested === true
    if (asked) {
      // Cancelled between the claim and the admission: stop what was admitted; the receipt says how it ended.
      try { await ask(route, profile, 'prompt.cancel', where) } catch { /* the receipt below says what happened */ }
    }
    refresh()
    const handoff = release
    release = null
    void follow(ctx, { ...run, ...where, cancel_requested: asked }, handoff)
    return { ok: true }
  } catch (err) {
    release?.()
    if (err instanceof Cancelled) {
      refresh()
      return { ok: false, cancelled: true, why: err.message }
    }
    const why = err instanceof Unconfirmed
      ? `The gateway did not confirm the request (${err.message}). Retry asks again under the same request, so it is never sent twice.`
      : `Could not start: ${err?.message || 'the gateway refused'}.`
    await report(ctx, run.id, { state: 'failed', detail: why })
    refresh()
    return { ok: false, why }
  }
}

// One admission's receipt as a run state. Anything the page does not recognize is null, and the run stays open.
function fromReceipt(rec, cancelRequested) {
  if (rec?.status === 'queued') return ['queued', 'Waiting its turn.']
  if (rec?.status === 'started') return ['running', 'Working on it.']
  const outcome = rec?.status === 'terminal' ? String(rec.outcome || '') : ''
  if (!outcome) return null
  if (outcome === 'completed') return ['completed', 'The run ended.']
  if (outcome === 'cancelled' || (cancelRequested && outcome !== 'failed')) return ['cancelled', 'Cancelled.']
  return ['failed', `The run ended: ${outcome}.`]
}

const LOST = 'Lost contact with the gateway; still checking how the run is going.'

// Follow an admitted run until the backend's record says it ended. The page only passes on what the receipt says: the
// backend ends a run when Hermes' own store shows it ended. Losing contact is not an outcome, so the run stays open
// (no Retry that could send it twice) and the page keeps asking, also after a reload (the watcher in register).
async function follow(ctx, run, release) {
  if (driving.has(run.id) || !run.admission_id || !run.session_id) {
    release?.()
    return
  }
  driving.add(run.id)
  let free = release
  let shown = run.detail
  const where = { session_id: run.session_id, admission_id: run.admission_id }
  const tell = async body => {
    const res = await report(ctx, run.id, body)
    if (res?.run && res.run.detail !== shown) {
      shown = res.run.detail
      refresh()
    }
    return res
  }
  const lost = async () => { if (shown !== LOST) await tell({ detail: LOST }) }
  try {
    const route = await routeFor(run.profile, run.connection)
    free = free || await hold(route)
    let misses = 0
    let last = ''
    for (let n = 0; n < 3000; n++) {
      let read = null
      try {
        read = fromReceipt(await ask(route, run.profile, 'prompt.receipt', where), run.cancel_requested)
      } catch { /* counted below */ }
      if (!read) {
        misses++
        last = ''
        await lost()
      } else {
        misses = 0
        const [state, detail] = read
        if (state !== last || !isOpen({ state }) || n % REPORT_EVERY === 0) {
          const now = await tell({ state, detail, ...where })
          if (now && !isOpen(now.run)) {
            refresh()
            return
          }
          last = now ? state : ''
        }
      }
      await wait(ctx, POLL_RUN_MS * Math.min(misses || 1, 15))
    }
  } catch (err) {
    // No route to the profile right now: left open, picked up again by the watcher. A run on another connection is not
    // lost: its own window follows it, and the backend looks it up in Hermes' own store when none does.
    if (!(err instanceof Elsewhere)) await lost()
  } finally {
    driving.delete(run.id)
    free?.()
  }
}

// One start at a time per notice in this window; the backend's record covers other windows and reloads.
async function once(item, fn) {
  const id = `${item.key}:${item.count}`
  if (starting.has(id)) return { ok: false, busy: true }
  starting.add(id)
  try {
    return await fn()
  } finally {
    starting.delete(id)
  }
}

// Run in background. The gateway is checked first, so a host that cannot do it leaves no run behind: `unsupported`
// tells the form to say why and point at Open in new chat. `retry` starts again after a failed or cancelled run;
// `repeat` does so without naming a profile or instructions.
function startWork(ctx, item, { profile, instructions = '', retry = false, repeat = false }) {
  return once(item, async () => {
    const here = connectionHere()
    let route
    try {
      route = await backgroundRoute(profile)
    } catch (err) {
      return { ok: false, unsupported: true, why: err?.message || 'The gateway did not answer.' }
    }
    let res
    try {
      res = await ctx.rest('/run-start', { method: 'POST', body: { key: item.key, count: item.count, connection: route.connectionId,
        ...(repeat ? { retry: true } : { profile, instructions, retry }) } })
    } catch (err) {
      return { ok: false, why: err?.message || 'The Inbox did not answer, so nothing was started.' }
    }
    refresh()
    if (!res?.ok) return { ok: false, why: res?.message || 'Nothing was started.' }
    if (!res.started) {
      host.notify({ kind: 'info', message: res.message })
      return { ok: true, started: false }
    }
    if (connectionHere() !== here) {
      const why = 'The window moved to another connection, so nothing was sent.'
      await report(ctx, res.run.id, { state: 'failed', detail: why })
      refresh()
      return { ok: false, why }
    }
    // A repeated request keeps its last profile (the record says which), and so its route.
    if (res.run.profile !== profile) {
      try {
        route = await backgroundRoute(res.run.profile, route.connectionId)
      } catch (err) {
        await report(ctx, res.run.id, { state: 'failed', detail: err?.message })
        refresh()
        return { ok: false, why: err?.message }
      }
    }
    const out = await launch(ctx, route, res.run, res.plan)
    if (out.ok) host.notify({ kind: 'info', message: res.message })
    return out.ok ? { ok: true, started: true } : out
  })
}

// A run you picked in a Review all chat: the tool there records it, and one open window starts it. The backend gives the
// plan to the first window that asks, so a second window or a second poll starts nothing.
const claiming = new Set()
async function pickUp(ctx, run) {
  if (claiming.has(run.id)) return
  claiming.add(run.id)
  try {
    const { connectionId } = await routeFor(run.profile, run.connection)
    const res = await ctx.rest('/run-claim', { method: 'POST', body: { run: run.id, connection: connectionId } })
    if (!res?.ok) return
    let route
    try {
      route = await backgroundRoute(res.run.profile, connectionId)
    } catch (err) {
      await report(ctx, run.id, { state: 'failed', detail: err?.message || 'The gateway did not answer.' })
      refresh()
      return
    }
    await launch(ctx, route, res.run, res.plan)
  } catch { /* no route here, or no answer from the backend: the next poll asks again, until the run expires */ } finally {
    claiming.delete(run.id)
  }
}

// Retry from the status line repeats the last attempt: its profile and instructions, which the backend kept.
const retryWork = (ctx, item) => startWork(ctx, item, { profile: item.run.profile, repeat: true })

// Stop a run. Before it reached the gateway the backend settles it; after, the gateway's own cancel does, and the
// notice says Cancelled only once the run really ended.
async function cancelRun(ctx, run) {
  let now
  try {
    now = (await ctx.rest('/run-cancel', { method: 'POST', body: { run: run.id } }))?.run
  } catch (err) {
    host.notifyError(err, 'Could not cancel that')
    return
  }
  refresh()
  if (!isOpen(now) || !now.admission_id) return
  try {
    await ask(await routeFor(now.profile, now.connection), now.profile, 'prompt.cancel', { session_id: now.session_id, admission_id: now.admission_id })
  } catch (err) {
    host.notify({ kind: 'error', message: `The run could not be stopped: ${err?.message || 'the gateway refused'}` })
    await report(ctx, now.id, { detail: 'Cancel was requested but the gateway did not confirm it.' })
    refresh()
  }
  void follow(ctx, now)
}

// Open a chat in a profile and hand its composer to `put` until it takes the text: the draft mounts a moment later.
async function inNewChat(ctx, profile, put) {
  if (typeof host.newChat !== 'function' || !host.composer) {
    host.notify({ kind: 'error', message: 'This version of Hermes cannot open a chat from here.' })
    return false
  }
  await host.newChat(profile)
  for (let n = 0; n < COMPOSER_TRIES; n++) {
    if (n) await wait(ctx, 150)
    if (await put(host.composer)) return true
  }
  host.notify({ kind: 'error', message: `A new chat is open in ${profile}, but its message box did not answer. Try again from the notice.` })
  return false
}

// A chat action: ask the notice's own plugin for a prompt at click time, then submit it after the new session hydrates.
// Resolve the notice's profile first, then open and submit to the exact session so Desktop never resolves a moving `new` destination.
async function inActionChat(ctx, profile, title, prompt) {
  if (typeof host.requestProfile !== 'function' || typeof host.openSession !== 'function' || !host.composer) {
    host.notify({ kind: 'error', message: 'This version of Hermes cannot open and submit a chat action.' })
    return false
  }
  const route = await routeFor(profile)
  const release = await hold(route)
  try {
    const made = await ask(route, profile, 'session.create', { source: 'tool', hidden: false, title })
    const id = made?.session_id
    if (!id) throw new Error('the gateway did not return a session')
    await host.openSession(id, { profile, awaitHydration: true, expectHistory: false })
    await wait(ctx, 300)
    for (let n = 0; n < COMPOSER_TRIES; n++) {
      if (n) await wait(ctx, 150)
      if (host.composer.submit(id, prompt)) return true
    }
    host.notify({ kind: 'error', message: `A chat is open in ${profile}, but its message box did not answer. Close it and try again.` })
    return false
  } finally {
    release()
  }
}

// Review all: the backend builds the prompt for the section and filter this page shows; the chat opens like a chat action.
function reviewAll(ctx, body) {
  return once({ key: 'review-all', count: 0 }, async () => {
    try {
      const res = await ctx.rest('/review-all', { method: 'POST', body })
      if (!res?.ok) {
        host.notify({ kind: 'info', message: res?.message || 'Nothing here to review.' })
        return { ok: false }
      }
      return { ok: await inActionChat(ctx, res.profile, res.title, res.prompt) }
    } catch (err) {
      host.notifyError(err, 'Could not open the review')
      return { ok: false }
    }
  })
}

// The daily skill review notice while it has something to decide: the one item Review all covers on Skills & memory.
const isSkillReview = item => item.type === 'notice' && item.section === 'skill-review' && !item.cleared &&
  (item.actions || []).some(a => a.kind === 'chat')

// Open in new chat: the prompt as a draft to edit and send. Text already waiting in the new chat is kept.
function draftWork(ctx, item, { profile, instructions = '' }) {
  return once(item, async () => {
    try {
      const res = await ctx.rest('/work-prompt', { method: 'POST', body: { key: item.key, count: item.count, profile, instructions } })
      if (!res?.ok) return { ok: false, why: res?.message || 'Could not prepare the message.' }
      const opened = await inNewChat(ctx, res.profile, async box => ((await box.getDraft('new')) || '').trim()
        ? box.insertText('new', res.prompt) : box.setDraft('new', res.prompt))
      if (opened) {
        try {
          await ctx.rest('/work-read', { method: 'POST', body: { key: item.key, count: item.count, first_seen: item.first_seen } })
        } catch (err) {
          host.notifyError(err, 'Could not mark the notice read')
        }
      }
      return { ok: opened }
    } catch (err) {
      return { ok: false, why: err?.message || 'Could not open a new chat.' }
    }
  })
}

function applySelected(ctx, selected, action) {
  return (async () => {
    let skipped = 0
    const failed = []
    for (const item of selected) {
      try {
        const res = await ctx.rest('/act', { method: 'POST', body: { key: item.key, count: item.count,
          last_seen: item.last_seen, action } })
        if (res?.changed) skipped++
      } catch (err) {
        failed.push(item)
      }
    }
    return { skipped, failed }
  })()
}

function staleSelectedNotices(items, selected) {
  const current = new Map(items.map(item => [item.key, item]))
  return Object.keys(selected).filter(key => {
    const item = current.get(key)
    const snapshot = selected[key]
    return !item || item.cleared || snapshot.count !== item.count || snapshot.last_seen !== item.last_seen
  }).map(key => current.get(key) || selected[key])
}

function selectedNotices(items, selected, selectionOrder) {
  return selectionOrder.map(key => {
    const snapshot = selected[key]
    if (!snapshot || snapshot.type !== 'notice') return null
    // Keep the selection-time identity even if the current Waiting/filter view no longer returns it.
    // The backend validates count and last_seen and reports changed or cleared notices as skipped.
    const current = items.find(item => item.key === key)
    return current && current.count === snapshot.count && current.last_seen === snapshot.last_seen && !current.cleared
      ? { ...snapshot, ...current } : snapshot
  }).filter(Boolean)
}

// Notices from one profile open where a single one would (sourceProfile); a mix opens in the active profile.
function selectedProfileName(items, known, active) {
  const same = items.length > 0 && items.every(item => (item.profile || '') === (items[0].profile || ''))
  return same ? sourceProfile(items[0], known, active) : (active || 'default')
}

function openManyWork(ctx, selected, profile) {
  return (async () => {
    try {
      const requests = selected.map(i => ({ key: i.key, count: i.count, last_seen: i.last_seen }))
      const res = await ctx.rest('/work-many', { method: 'POST', body: { notices: requests, profile } })
      if (!res?.ok) {
        host.notify({ kind: 'info', message: res?.message || 'No selected notices are still available.' })
        return { ok: false }
      }
      if (res.skipped?.length) host.notify({ kind: 'info', message: `Skipped ${res.skipped.length} changed or cleared notice${res.skipped.length === 1 ? '' : 's'}.` })
      const opened = await inNewChat(ctx, res.profile, async box => ((await box.getDraft('new')) || '').trim()
        ? box.insertText('new', res.prompt) : box.setDraft('new', res.prompt))
      if (opened) {
        for (const item of res.notices) {
          try { await ctx.rest('/work-read', { method: 'POST', body: { key: item.key, count: item.count, first_seen: item.first_seen } }) }
          catch (err) { host.notifyError(err, 'Could not mark a notice read') }
        }
      }
      return { ok: opened }
    } catch (err) {
      host.notifyError(err, 'Could not open selected notices')
      return { ok: false }
    }
  })()
}

// Chat actions submit the prompt the source plugin gives at click time, in a newly created visible chat.
function chatAction(ctx, item, action) {
  return once(item, async () => {
    try {
      const res = await ctx.rest('/chat-action', { method: 'POST', body: { key: item.key, count: item.count, action } })
      if (!res?.ok) {
        host.notify({ kind: 'info', message: res?.message || 'That is no longer offered.' })
        return { ok: false }
      }
      return { ok: await inActionChat(ctx, res.profile, `Inbox: ${item.title || 'Notice'}`, res.prompt) }
    } catch (err) {
      host.notifyError(err, 'Could not open that chat')
      return { ok: false }
    }
  })
}

function openResult(run) {
  void host.openSession(run.session_id, { profile: run.profile })
}

const RUN_LABEL = { queued: 'Working', running: 'Working', completed: 'Finished', failed: 'Failed', cancelled: 'Cancelled' }

// One status line per run. Finished is muted, not green: the run ended, which does not say the problem is fixed.
function RunStatus({ ctx, run, retry, busy, earlier }) {
  if (!run) return null
  return jsxs('div', { className: 'acl-run', 'data-state': run.state, role: 'status', children: [
    jsx(Badge, { variant: run.active ? undefined : run.state === 'failed' ? 'destructive' : 'muted', size: 'xs',
      children: `${earlier ? 'Earlier run: ' : ''}${RUN_LABEL[run.state]}` }),
    jsx('span', { className: 'acl-item-status', children: [run.profile, run.detail].filter(Boolean).join(' · ') }),
    run.active && (run.cancel_requested ? jsx('span', { className: 'acl-item-status', children: 'Cancelling' })
      : jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => void cancelRun(ctx, run), children: 'Cancel' })),
    !run.active && run.session_id && jsx(Button, { size: 'sm', variant: 'outline', onClick: () => openResult(run), children: 'Open result' }),
    !run.active && run.state !== 'completed' && retry && jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: retry, children: 'Retry' })
  ] })
}

// The profiles the app can reach; the notice's own is preselected when it is one of them.
function useProfiles() {
  const query = useQuery({ queryKey: [ID, 'profiles'], queryFn: async () => (typeof host.profileRoutes === 'function'
    ? [...new Set((await routes()).map(targetOf).filter(Boolean))].sort() : []) })
  return { profiles: query.data || [], ready: query.isSuccess === true }
}

// Where a notice is worked on unless you pick another profile: the one it came from, else `default`. `active` is only
// for a connection that has no `default` profile.
function sourceProfile(item, known, active) {
  if (item.profile && known.includes(item.profile)) return item.profile
  if (known.includes('default')) return 'default'
  return active || known[0] || 'default'
}

function WorkForm({ ctx, item, active, note, close }) {
  const profileQuery = useProfiles()
  const known = profileQuery.profiles
  const [picked, setPicked] = useState('')
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [why, setWhy] = useState(note || '')
  const profile = picked || sourceProfile(item, known, active)
  const profiles = known.includes(profile) ? known : [profile, ...known]
  const over = item.run && !item.run.active && item.run.state !== 'completed'
  const blocked = item.run?.active ? 'Already working on this notice.'
    : item.run?.state === 'completed' ? 'A run already finished for this notice. Open its result, or continue in a new chat.' : ''
  const go = async fn => {
    setBusy(true)
    setWhy('')
    const res = await fn(ctx, item, { profile, instructions: text.trim(), ...(over && fn === startWork ? { retry: true } : {}) })
    setBusy(false)
    if (res.ok) close()
    else if (!res.busy) setWhy(res.unsupported ? `${res.why} You can open it in a new chat instead.` : res.why || '')
  }
  return jsxs('div', { className: 'acl-work', children: [
    jsx(Textarea, { autoFocus: true, rows: 2, maxLength: 2000, value: text, 'aria-label': 'Instructions',
      placeholder: 'Instructions (optional). The notice itself is included.', onChange: e => setText(e.target.value) }),
    jsxs('div', { className: 'acl-work-row', children: [
      jsx('span', { className: 'acl-work-label', children: 'Profile' }),
      jsxs(Select, { value: profile, onValueChange: setPicked, disabled: busy, children: [
        jsx(SelectTrigger, { size: 'sm', 'aria-label': 'Profile', children: jsx(SelectValue, {}) }),
        jsx(SelectContent, { children: profiles.map(p => jsx(SelectItem, { value: p, children: p }, p)) })
      ] }),
      jsx('span', { className: 'acl-inbox-bar-fill' }),
      jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: close, children: 'Close' }),
      jsx(Button, { size: 'sm', variant: 'outline', disabled: busy, onClick: () => void go(draftWork), children: 'Open in new chat' }),
      jsx(Button, { size: 'sm', disabled: busy || !!blocked, title: 'Uses the profile’s model. No chat opens.',
        onClick: () => void go(startWork), children: 'Run in background' })
    ] }),
    (why || blocked) && jsx('div', { className: 'acl-work-note', role: 'status', children: why || blocked }),
    !blocked && jsx('div', { className: 'acl-work-note',
      children: 'The notice is marked read when the background run starts, and unread again if the run fails.' })
  ] })
}

function wantsPopup(item, mode) {
  if (mode === 'everything') return true
  if (mode !== 'needs-you') return false
  return item.needs_you || item.level === 'error' || item.level === 'warning'
}

function Meta({ item, showSection }) {
  const profiles = item.type === 'question' && Array.isArray(item.profiles) ? item.profiles.join(', ') : item.profile
  const bits = [profiles, item.source && !['notice', 'script', item.section].includes(item.source) ? item.source : '',
    item.count > 1 ? `${item.type === 'notice' ? 'repeated' : 'seen'} ${item.count}x` : '', ago(item.last_seen)]
  return jsxs('div', { className: 'acl-item-meta', children: [
    showSection && jsx(Badge, { variant: 'muted', size: 'xs', children: item.section_label }),
    item.needs_you && jsx(Badge, { variant: 'warn', size: 'xs', children: 'Needs you' }),
    item.type === 'notice' && LEVEL_BADGE[item.level] && jsx(Badge, { variant: LEVEL_BADGE[item.level], size: 'xs',
      children: item.level === 'success' ? 'Done' : item.level === 'warning' ? 'Warning' : 'Error' }),
    jsx('span', { children: bits.filter(Boolean).join(' · ') }),
    item.task && jsx(Button, { variant: 'link', size: 'inline', onClick: () => host.navigate('/kanban'),
      children: `card ${item.task}` })
  ] })
}

function Item({ ctx, item, act, busy, showSection, active, reviewInBar, selected, onSelect }) {
  const profileQuery = useProfiles()
  const from = sourceProfile(item, profileQuery.profiles, active)
  const [working, setWorking] = useState(false)
  const [workNote, setWorkNote] = useState('')
  const [pending, setPending] = useState(false)
  const [raw, setRaw] = useState(false)
  const [revising, setRevising] = useState(false)
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const question = item.type === 'question'
  // One Review all: with the button in the top bar, the skill review notice does not repeat it.
  const actions = (item.actions || []).filter(a => !(reviewInBar && a.kind === 'chat' && isSkillReview(item)))
  const answerable = question && (item.state === 'open' || item.state === 'snoozed')
  const send = (action, extra) => act({ key: item.key, action, count: item.count, last_seen: item.last_seen, ...extra })
  const options = question ? [...item.options].sort((a, b) => Number(b.recommended) - Number(a.recommended)) : []
  const long = (item.text || '').length > 280 || (item.text || '').split('\n').length > 4
  const json = question ? null : parseJson(item.text)
  const during = async fn => {
    setPending(true)
    const res = await fn()
    setPending(false)
    return res
  }
  // A Retry the host cannot do opens the form, which says why and offers a new chat.
  const retry = async () => {
    const res = await during(() => retryWork(ctx, item))
    if (res.ok || res.busy || res.cancelled) return
    setWorkNote(res.unsupported ? `${res.why} You can open it in a new chat instead.` : res.why || '')
    setWorking(true)
  }
  // One click: a new chat in the notice's own profile with the request as a draft.
  const openChat = async () => {
    const res = await during(() => draftWork(ctx, item, { profile: from }))
    if (!res.ok && res.why) host.notify({ kind: 'error', message: res.why })
  }
  const onOpen = () => {
    setOpen(!open)
    if (!item.read) send('read')
  }

  return jsxs('article', { className: 'acl-item', 'data-state': item.state, 'data-read': item.read,
    'data-cleared': item.cleared, children: [
      !question && !item.cleared && jsx('input', { type: 'checkbox', checked: !!selected,
        'aria-label': `Select ${item.title || 'notice'} for bulk action`, onClick: e => e.stopPropagation(),
        onChange: () => onSelect(item), className: 'acl-item-select' }),
      !item.read && jsx('span', { className: 'acl-item-dot', 'aria-label': 'Unread' }),
      jsxs('div', { className: 'acl-item-main', role: 'button', tabIndex: 0, onClick: onOpen,
        onKeyDown: e => { if (e.key === 'Enter') onOpen() }, children: [
          jsx('h3', { className: 'acl-item-title', children: item.title }),
          jsx(Meta, { item, showSection }),
          json && !raw ? jsx(JsonView, { value: json, rows: open ? JSON_ROWS : 4 })
            : item.text && jsx('div', { className: 'acl-item-text', 'data-clamp': long && !open, children: item.text }),
          question && item.why && jsxs('div', { className: 'acl-item-why', children: [jsx('b', { children: 'Why ' }), item.why] }),
          question && item.need && jsxs('div', { className: 'acl-item-why', children: [jsx('b', { children: 'Needed ' }), item.need] })
        ] }),
      question && (!answerable || item.state === 'snoozed') && STATE_LINE[item.state] &&
        jsx('div', { className: 'acl-item-status', children: STATE_LINE[item.state](item) }),
      !question && item.snooze_until && jsx('div', { className: 'acl-item-status',
        children: `Snoozed until ${new Date(item.snooze_until * 1000).toLocaleString()}` }),
      answerable && !revising && jsxs('div', { className: 'acl-actions', children: [
        ...options.map(o => jsx(Button, {
          key: o.action, size: 'sm', variant: o.recommended ? 'default' : 'outline', disabled: busy,
          title: o.description || undefined, onClick: () => send(o.action), children: o.label
        })),
        options.length > 0 && jsx('span', { className: 'acl-actions-sep', 'aria-hidden': true }),
        item.state === 'open' && jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => send('s'),
          children: 'Snooze 1d' }),
        jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => setRevising(true), children: 'Revise' }),
        jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, title: 'Acknowledge and clear it',
          onClick: () => send('clear'), children: 'Clear' })
      ] }),
      answerable && revising && jsxs('div', { className: 'acl-revise', children: [
        jsx(Textarea, { autoFocus: true, rows: 3, maxLength: 1000, value: text, placeholder: 'What should change?',
          onChange: e => setText(e.target.value),
          onKeyDown: e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && text.trim()) send('r', { text }) } }),
        jsxs('div', { className: 'acl-revise-row', children: [
          jsx(Button, { size: 'sm', variant: 'ghost', onClick: () => { setRevising(false); setText('') }, children: 'Cancel' }),
          jsx(Button, { size: 'sm', disabled: busy || !text.trim(), onClick: () => send('r', { text }),
            children: 'Send revision' })
        ] })
      ] }),
      json && jsx('div', { children: jsx(Button, { variant: 'link', size: 'inline', onClick: () => setRaw(v => !v),
        children: raw ? 'Show formatted' : 'Show raw text' }) }),
      !question && item.note && jsx('div', { className: 'acl-item-status', children: item.note }),
      !question && !item.cleared && jsxs('div', { className: 'acl-actions', children: [
        // Fix actions run in the plugin that posted the notice (POST /act, action fix); one click, one notice. A chat
        // action starts a new chat with the source plugin's prompt, resolved at click time.
        ...actions.map((a, n) => jsx(Button, { key: `fix-${a.id}`, size: 'sm',
          variant: n === 0 ? 'default' : 'outline', disabled: busy || pending,
          onClick: () => (a.kind === 'chat' ? void during(() => chatAction(ctx, item, a.id)) : send('fix', { fix: a.id })),
          children: a.label })),
        actions.length > 0 && jsx('span', { className: 'acl-actions-sep', 'aria-hidden': true }),
        jsx(Button, { size: 'sm', variant: 'outline', disabled: pending || !profileQuery.ready,
          title: 'A new chat with this notice as a draft. Nothing is sent until you send it.',
          onClick: () => void openChat(), children: `Open chat in ${from}` }),
        jsx(Button, { size: 'sm', variant: 'outline', disabled: pending, 'aria-expanded': working,
          onClick: () => { setWorkNote(''); setWorking(v => !v) }, children: 'Work on it' }),
        jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => send(item.read ? 'unread' : 'read'),
          children: item.read ? 'Mark unread' : 'Mark read' }),
        jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy,
          onClick: () => send(item.snooze_until ? 'unsnooze' : 'snooze'),
          children: item.snooze_until ? 'End snooze' : 'Snooze 1d' }),
        jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => send('clear'), children: 'Clear' })
      ] }),
      !question && !item.cleared && working && jsx(WorkForm, { ctx, item, active, note: workNote, close: () => setWorking(false) }, workNote),
      !question && jsx(RunStatus, { ctx, run: item.run, busy: pending, retry: item.cleared ? null : () => void retry() }),
      !question && jsx(RunStatus, { ctx, run: item.earlier_run, earlier: true })
    ] })
}

function clearSelection(setSelected, setSelectionOrder) {
  setSelected({})
  setSelectionOrder([])
}

function InboxPage({ ctx }) {
  const [view, setView] = useState('waiting')
  const [selected, setSelected] = useState({})
  const [selectionOrder, setSelectionOrder] = useState([])
  const [multiBusy, setMultiBusy] = useState(false)
  const [showSettings, setShowSettings] = useState(false)
  const [section, setSection] = useState(() => ctx.storage.get('section', 'all'))
  const pick = id => {
    setSection(id); ctx.storage.set('section', id)
    setSelected(current => Object.fromEntries(Object.entries(current).filter(([, i]) => id === 'all' || i.section === id)))
    setSelectionOrder(current => current.filter(key => id === 'all' || selected[key]?.section === id))
  }
  const [filter, setFilter] = useState(() => {
    const saved = ctx.storage.get('filter', 'any')
    return FILTER_QUERY[saved] === undefined ? 'any' : saved
  })
  const pickFilter = id => {
    setFilter(id); ctx.storage.set('filter', id)
    setSelected(current => Object.fromEntries(Object.entries(current).filter(([, i]) =>
      id === 'any' || (id === 'unread' ? !i.read : i.type === 'notice' && i.level === 'error'))))
    setSelectionOrder(current => current.filter(key => {
      const item = selected[key]
      return item && (id === 'any' || (id === 'unread' ? !item.read : item.type === 'notice' && item.level === 'error'))
    }))
  }
  const filtered = filter !== 'any'
  // "Show them here": successful Wait released notices the setting hides, for this page visit only.
  const [revealed, setRevealed] = useState(false)
  const query = useQuery({
    queryKey: [...KEY, view, filter, revealed],
    queryFn: () => ctx.rest(`/items?view=${view}&seen=true${FILTER_QUERY[filter] || ''}${revealed ? '&wait_released=true' : ''}`),
    refetchInterval: POLL_MS
  })
  const done = res => {
    if (res && !res.ok && res.message) host.notify({ kind: 'info', message: res.message })
    else if (res?.message && !/^Marked (read|unread)\.$/.test(res.message)) host.notify({ kind: 'success', message: res.message })
    queryClient.invalidateQueries({ queryKey: KEY })
  }
  const act = useMutation({ mutationFn: body => ctx.rest('/act', { method: 'POST', body }), onSuccess: done,
    onError: err => host.notifyError(err, 'Could not update the Inbox') })
  const bulk = useMutation({ mutationFn: body => ctx.rest('/bulk', { method: 'POST', body: { ...body, wait_released: revealed } }), onSuccess: done,
    onError: err => host.notifyError(err, 'Could not update the Inbox') })

  const data = query.data
  const sections = data?.sections || {}
  const items = (data?.items || []).filter(i => section === 'all' || i.section === section)
  const scope = section === 'all' ? null : section
  const selectedItems = selectedNotices(items, selected, selectionOrder)
  const staleSelected = staleSelectedNotices(items, selected)
  const reach = useProfiles()
  const manyIn = selectedProfileName(selectedItems, reach.profiles, data?.active_profile)
  const toggleSelected = item => {
    if (selected[item.key]) {
      setSelected(current => { const next = { ...current }; delete next[item.key]; return next })
      setSelectionOrder(current => current.filter(key => key !== item.key))
    } else {
      setSelected(current => ({ ...current, [item.key]: { key: item.key, count: item.count, last_seen: item.last_seen, section: item.section,
        type: item.type, level: item.level, read: item.read, profile: item.profile } }))
      setSelectionOrder(current => [...current, item.key])
    }
  }
  const bulkSelected = async action => {
    setMultiBusy(true)
    const current = selectedItems.slice()
    const { skipped, failed } = await applySelected(ctx, current, action)
    if (skipped) host.notify({ kind: 'info', message: `Skipped ${skipped} notice${skipped === 1 ? '' : 's'} that changed since selection.` })
    if (failed.length) {
      host.notify({ kind: 'warning', message: `${current.length - failed.length} notice${current.length - failed.length === 1 ? '' : 's'} updated; ${failed.length} could not be updated and remain selected.` })
      const remaining = new Set(failed.map(item => item.key))
      setSelected(Object.fromEntries(current.filter(item => remaining.has(item.key)).map(item => [item.key, selected[item.key]])))
      setSelectionOrder(currentOrder => currentOrder.filter(key => remaining.has(key)))
    } else {
      setSelected({})
      setSelectionOrder([])
    }
    setMultiBusy(false)
    queryClient.invalidateQueries({ queryKey: KEY })
  }
  // With a filter on, each tab counts what the filter keeps there; without one, what is unread.
  const tab = id => {
    const n = id === 'all' ? (filtered ? data?.matching : data?.unread)
      : (filtered ? sections[id]?.matching : sections[id]?.unread)
    const label = id === 'all' ? 'All' : (sections[id]?.label || SECTION_LABELS[id] || id)
    return { id, label: n ? `${label} ${n}` : label }
  }
  const unreadHere = items.filter(i => !i.read).length
  const readNotices = items.filter(i => i.type === 'notice' && i.read && !i.cleared).length
  // Review all covers what the page shows. On Skills & memory that is the skill review, which decides every proposal in it.
  const [reviewing, setReviewing] = useState(false)
  const reviewInBar = data?.review_all === true && view === 'waiting'
  const toReview = section === 'skill-review' ? items.filter(isSkillReview).length : items.length
  const review = async () => {
    setReviewing(true)
    await reviewAll(ctx, { section: scope, filter, wait_released: revealed })
    setReviewing(false)
  }

  const head = jsxs('header', { className: 'acl-inbox-head', children: [
    jsx('h2', { className: 'acl-inbox-title', children: 'Advanced Inbox' }),
    jsx('span', { className: 'acl-inbox-sub', children: data
      ? [data.needs_you ? `${data.needs_you} need${data.needs_you === 1 ? 's' : ''} you` : 'Nothing needs you',
          data.unread ? `${data.unread} unread` : ''].filter(Boolean).join(' · ')
      : '' }),
    query.isFetching && jsx(GlyphSpinner, { ariaLabel: 'Refreshing' }),
    jsx(Button, { size: 'sm', variant: showSettings ? 'secondary' : 'ghost', onClick: () => setShowSettings(v => !v),
      'aria-pressed': showSettings, children: 'Settings' }),
    jsx(SegmentedControl, { value: view, onChange: id => { setView(id); clearSelection(setSelected, setSelectionOrder) },
      options: [{ id: 'waiting', label: 'Waiting' }, { id: 'all', label: 'All' }] })
  ] })

  const bar = jsxs('div', { className: 'acl-inbox-bar', children: [
    jsx(SegmentedControl, { value: section, onChange: pick, options: SECTIONS.map(tab) }),
    jsx(SegmentedControl, { value: filter, onChange: pickFilter, options: FILTERS }),
    jsx('span', { className: 'acl-inbox-bar-fill' }),
    // Bulk actions work on the whole section; under Errors they would reach notices the filter hides.
    jsxs('div', { className: 'acl-inbox-bulk', children: [
      (selectedItems.length > 0 || staleSelected.length > 0) && jsxs('div', { className: 'acl-inbox-bulk', role: 'group', 'aria-label': 'Selected notices', children: [
          staleSelected.length > 0 && jsx('span', { role: 'status', children: `${staleSelected.length} selected notice${staleSelected.length === 1 ? ' is' : 's are'} changed, cleared, or no longer in this view. Unselect and choose a current notice.` }),
          selectedItems.length > 0 && jsx('span', { role: 'status', children: `${selectedItems.length} selected${selectedItems.length > 10 ? ' · Open a chat supports up to 10 notices' : ''}` }),
          jsx(Button, { size: 'sm', disabled: multiBusy || !reach.ready || selectedItems.length === 0 || selectedItems.length > 10, onClick: async () => {
            setMultiBusy(true); const result = await openManyWork(ctx, selectedItems, manyIn); setMultiBusy(false)
            if (result.ok) clearSelection(setSelected, setSelectionOrder)
          }, children: `Open ${selectedItems.length} in one chat in ${manyIn}` }),
          jsx(Button, { size: 'sm', variant: 'ghost', disabled: multiBusy || selectedItems.length === 0, onClick: () => void bulkSelected('read'), children: 'Mark read' }),
          jsx(Button, { size: 'sm', variant: 'ghost', disabled: multiBusy || selectedItems.length === 0, onClick: () => void bulkSelected('snooze'), children: 'Snooze 1d' }),
          jsx(Button, { size: 'sm', variant: 'ghost', disabled: multiBusy || selectedItems.length === 0, onClick: () => void bulkSelected('clear'), children: 'Clear' }),
          jsx(Button, { size: 'sm', variant: 'ghost', disabled: multiBusy, onClick: () => clearSelection(setSelected, setSelectionOrder), children: 'Unselect' })
        ] }),
        view === 'waiting' && reviewInBar && jsx(Button, { size: 'sm', disabled: reviewing || !toReview, onClick: () => void review(),
        title: section === 'skill-review'
          ? 'Opens a chat that goes through the waiting skill review and asks you before each decision. Proposals asked one by one are answered below.'
          : `Opens a chat that goes through the ${toReview === 1 ? 'item' : `${toReview} items`} shown here and asks you before each change.`,
        children: toReview ? `Review all ${toReview}` : 'Review all' }),
      view === 'waiting' && filter !== 'errors' && jsx(Button, { size: 'sm', variant: 'ghost', disabled: bulk.isPending || !unreadHere,
        onClick: () => bulk.mutate({ action: 'read', section: scope }), children: 'Mark all read' }),
      view === 'waiting' && filter !== 'errors' && jsx(Button, { size: 'sm', variant: 'ghost', disabled: bulk.isPending || !readNotices,
        title: 'Clear the notices already read. Questions are never cleared in bulk.',
        onClick: () => bulk.mutate({ action: 'clear', section: scope }), children: 'Clear read' })
    ] })
  ] })

  let body
  if (query.isError) {
    body = jsx(ErrorState, { title: 'Inbox unavailable',
      description: 'The Inbox did not answer for this agent. On Hermes 1.0 each profile loads its own plugins: ' +
        'add advanced-inbox to this profile’s plugins.enabled (hermes -p <profile> plugins enable advanced-inbox).' })
  } else if (!data) {
    body = jsx(GlyphSpinner, { ariaLabel: 'Loading' })
  } else if (items.length === 0) {
    body = filtered
      ? jsx(EmptyState, { title: filter === 'errors' ? 'No errors' : 'Nothing unread',
        description: 'Nothing here matches the filter. Choose Everything to see the rest.' })
      : jsx(EmptyState, { title: view === 'all' ? 'Nothing here yet' : 'Nothing waiting',
        description: 'Questions, skill and memory proposals, cron failures, Kanban waits, alerts and custom notices show up here.' })
  } else {
    body = jsx('div', { className: 'acl-inbox-list', children: items.map(item =>
      jsx(Item, { ctx, item, active: data.active_profile, busy: act.isPending, showSection: section === 'all', reviewInBar,
        selected: !!selected[item.key], onSelect: toggleSelected, act: b => act.mutate(b) },
        `${item.key}:${item.count}`)) })
  }

  const foot = data && jsx('div', { className: 'acl-inbox-foot', children: [
    !data.clarify ? 'Questions need Advanced Clarify; this Inbox shows notices only.' : '',
    data.clarify && !data.telegram ? 'New questions come here instead of Telegram while you use this Inbox.' : '',
    data.hidden_wait_released > 0
      ? ` ${data.hidden_wait_released} successful Wait released notice${data.hidden_wait_released === 1 ? '' : 's'} hidden (no action needed).` : '',
    revealed ? ' Showing successful Wait released notices on this page only.' : '',
    data.spooled > 0 ? ` ${data.spooled} more waiting for the gateway to pick up.` : '',
    data.clarify && !data.delivering ? ' The gateway delivery loop is not running in this process; answers apply on its next pass.' : ''
  ].join('').trim() || null })
  const reveal = data && (data.hidden_wait_released > 0 || revealed) && jsx('div', { children:
    jsx(Button, { variant: 'link', size: 'inline', onClick: () => setRevealed(v => !v),
      children: revealed ? 'Hide them again' : 'Show them here' }) })

  return jsx('div', { className: 'acl-inbox', children: jsxs('div', { className: 'acl-inbox-inner',
    children: [head, showSettings && jsx('div', { className: 'acl-panel', children: jsx(SettingsPage, { ctx, inPage: true }) }),
      bar, body, foot, reveal] }) })
}

// Shown in the page (Settings button) and under Settings ▸ Plugins. Pop-ups live on this computer; storage is
// the active profile's setting, shown read only and edited in Hermes' own plugin settings form.
function SettingsPage({ ctx, inPage, onHideInbox = setHideInbox }) {
  const mode = useValue($popups)
  const hideInbox = useValue($hideInbox)
  const query = useQuery({ queryKey: [ID, 'settings'], queryFn: () => ctx.rest('/settings') })
  const s = query.data
  return jsxs('div', { className: 'acl-settings', children: [
    jsx('h3', { children: 'Pop-up notifications' }),
    jsx('p', { children: 'A Windows or macOS notification when something new reaches the Inbox while you are away from ' +
      'Hermes. Needs you: questions and proposals waiting on a decision, plus warnings and errors. The app\'s own ' +
      'Settings ▸ Notifications ▸ Plugin notifications switch must be on too.' }),
    jsx(SegmentedControl, { value: mode, options: POPUPS, onChange: id => { $popups.set(id); ctx.storage.set('popups', id) } }),
    jsx('h3', { children: 'Hermes\' built-in Inbox' }),
    jsx('p', { children: 'Hide the sidebar row of Hermes\' own Inbox (finished scheduled jobs). Advanced Cron incident, recovery, copy, and redirect notices may appear here when Advanced Cron is installed; scheduled-job results do not. Shown keeps the built-in Inbox visible.' }),
    jsx(SegmentedControl, { value: hideInbox ? 'hidden' : 'shown', options: HIDE_INBOX_OPTIONS, onChange: id => onHideInbox(id === 'hidden') }),
    jsx('h3', { children: 'Where notices go' }),
    jsx('p', { children: 'Each plugin has a notices setting (auto, inbox, telegram or both) in its plugin settings. With ' +
      'auto, notices come here while you use the Advanced Inbox and go to Telegram (or the skill digest) otherwise. ' +
      "Hermes' own Inbox (finished scheduled jobs) is separate." }),
    jsx('h3', { children: 'Wait released notices' }),
    jsx('p', { children: 'A Kanban wait that released normally is hidden by default, and is not counted as unread. ' +
      'Timeouts, spent release budgets and errors always show. Show them here, under the list, lists them for ' +
      'this visit; turn on Show successful Wait released notices under Settings ▸ Plugins ▸ Advanced Inbox to ' +
      'always list them. Nothing is deleted either way.' }),
    jsx('h3', { children: 'This profile' }),
    s && s.ok ? jsxs('div', { children: [
      jsx(ListRow, { title: 'Shared Inbox', description: 'One Inbox under the root home for every profile that turns this on.',
        action: jsx(Badge, { children: s.shared_inbox ? 'On' : 'Off' }) }),
      jsx(ListRow, { title: 'Questions', description: 'Advanced Clarify questions appear here only when Clarify is enabled in this profile.',
        action: jsx(Badge, { children: s.clarify ? 'Clarify on' : 'Clarify off' }) }),
      jsx(ListRow, { title: 'Review all', description: `A button in the top bar that opens a chat in ${s.review_profile}, goes through the items shown and asks you before each change. Skills & memory opens in the skill review's own profile.`,
        action: jsx(Badge, { children: s.review_all_button ? 'On' : 'Off' }) })
    ] }) : jsx('p', { children: query.isError || (s && !s.ok) ? (s?.message || 'Settings unavailable for this profile.') : 'Loading…' }),
    inPage && jsx('div', { children: jsx(Button, { size: 'sm', onClick: () => host.navigate(pluginSettingsHref(ID)),
      children: 'Edit in Settings' }) }),
    jsx('h3', { children: 'Advanced plugins in this profile' }),
    jsx('p', { children: 'The settings of every Advanced plugin enabled in this profile, from each plugin\'s own ' +
      'settings definition. Secrets show only whether they are set. Edit opens Hermes\' own form for that plugin.' }),
    jsx(PluginSettings, { ctx })
  ] })
}

export default {
  id: ID,
  name: 'Advanced Inbox',
  description: 'Everything the advanced plugins used to send to Telegram, in one page: answer, approve, work on it, read, clear.',
  defaultEnabled: false,
  register(ctx) {
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    ctx.onDispose(() => style.remove())
    $popups.set(ctx.storage.get('popups', 'needs-you'))

    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: PATH }, render: () => jsx(InboxPage, { ctx }) },
      { id: 'open', area: PALETTE_AREA, data: { id: `${ID}.open`, label: 'Open Advanced Inbox',
        keywords: ['inbox', 'clarify', 'questions', 'skill review', 'memory', 'cron', 'notifications'],
        run: () => host.navigate(PATH) } }
    ])

    // Supported way to hide Hermes' built-in Inbox row: contribute a sidebar-nav preference. Only the `inbox`
    // id is ever listed; a host that does not know it ignores it. Removed automatically on disable.
    let disposeHide = () => {}
    const applyHideInbox = hide => {
      $hideInbox.set(hide)
      disposeHide()
      disposeHide = hide
        ? ctx.register({ id: 'hide-builtin-inbox', area: SIDEBAR_NAV_PREFS_AREA, data: { hide: ['inbox'] } })
        : () => {}
    }
    setHideInbox = hide => { ctx.storage.set('hideBuiltinInbox', hide); applyHideInbox(hide) }
    applyHideInbox(ctx.storage.get('hideBuiltinInbox', false) === true)
    ctx.onDispose(() => disposeHide())

    ctx.registerSettingsPage({ id: 'inbox', title: 'Advanced Inbox', icon: 'inbox', render: () => jsx(SettingsPage, { ctx, onHideInbox: setHideInbox }) })

    // Sidebar row right under Kanban (order 50), with the unread count; re-registered when it changes.
    let disposeNav = () => {}
    let navUnread = -1
    const nav = unread => {
      if (unread === navUnread) return
      navUnread = unread
      disposeNav()
      disposeNav = ctx.register({ id: 'nav', area: SIDEBAR_NAV_AREA, order: 51,
        data: { path: PATH, label: unread ? `Advanced Inbox ${unread}` : 'Advanced Inbox', codicon: 'inbox' } })
    }
    nav(0)

    // "Needs you" on Kanban cards whose worker waits on an open question. decorate() must stay a pure
    // lookup, so the set is refreshed by the watcher and the contribution re-registered when it changes.
    let tasks = new Set()
    let disposeBadge = () => {}
    const paint = () => {
      disposeBadge()
      const open = tasks
      disposeBadge = ctx.register({ id: 'needs-you', area: KANBAN_CARD_AREAS.badges, data: {
        decorate: card => (open.has(card.id) && card.status === 'blocked'
          ? { label: 'Needs you', tone: 'orange', tooltip: 'Its question is waiting in the Advanced Inbox.' } : null)
      } })
    }
    paint()

    // The watcher: unread count, badges and pop-ups for items it has not seen before. The first pass only
    // records what is already there, so opening the app never replays old items.
    let seen = null
    const watch = async () => {
      let res
      try {
        res = await ctx.rest('/items?view=waiting')
      } catch {
        return // backend off for this agent: no count, no badges, no pop-ups
      }
      nav(res?.unread || 0)
      for (const run of res?.active_runs || []) {
        if (run.admission_id) void follow(ctx, run) // also after a reload
        else if (run.handoff) void pickUp(ctx, run)
      }
      const next = new Set(res?.tasks || [])
      if (next.size !== tasks.size || [...next].some(t => !tasks.has(t))) {
        tasks = next
        paint()
      }
      const current = new Set((res?.items || []).map(i => `${i.key}:${i.count}`))
      if (seen) {
        const mode = $popups.get()
        for (const item of res?.items || []) {
          if (!seen.has(`${item.key}:${item.count}`) && !item.read && wantsPopup(item, mode)) {
            ctx.os.notify({ title: item.needs_you ? `Needs you: ${item.title}` : item.title,
              body: [item.section_label, parseJson(item.text) ? '' : item.text].filter(Boolean).join(' · ').slice(0, 240), activate: PATH })
          }
        }
      }
      seen = current
    }
    void watch()
    ctx.setInterval(watch, WATCH_MS)
    for (const event of EVENTS) {
      ctx.onEvent(event, () => {
        queryClient.invalidateQueries({ queryKey: KEY })
        void watch()
      })
    }
    ctx.onDispose(() => { disposeBadge(); disposeNav() })
  }
}
