"""Work on it, the page half: the real ``desktop/plugin.js`` under node with a stubbed SDK, a scripted gateway and a small
backend that keeps the run record (skipped without node). Nothing here talks to a real gateway."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SRC = (Path(__file__).resolve().parents[1] / "desktop" / "plugin.js").read_text(encoding="utf-8")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not available")

HARNESS = r"""
import { __t } from './plugin.mjs'
import { host } from './sdk.mjs'
import { connect } from './desktop_gateway.mjs'
const out = {}
const tick = () => new Promise(r => setImmediate(r))
const settle = async () => { for (let i = 0; i < 30; i++) await tick() }
let rpc, sock, rest, notes, front, record, conf, polls
let runs = 0  // ids differ across scenarios: the page follows a run id once

const reset = (over = {}) => {
  rpc = []; sock = []; rest = []; notes = []; front = []; record = null; polls = 0
  conf = { caps: ['durable-admission-v1'], receipts: [{ status: 'started' }], fail: {}, failTimes: {}, draft: '', composerAfter: 0,
    connection: 'c1', primary: 'base', own: [], served: ['base', 'garden', 'kitchen'],
    routes: ['garden', 'kitchen'].map(p => ({ connectionId: 'c1', mode: 'local', profile: p, targetProfile: p })), ...over }
  host.notify = m => notes.push(m.message)
  host.notifyError = (e, m) => notes.push(m)
  host.navigate = p => front.push(['navigate', p])
  host.openSession = async (id, o) => {
    front.push(['openSession', id, o.profile, o])
    if (conf.openFails) throw new Error('session could not open')
    if (o.awaitHydration) await conf.openGate
  }
  host.newChat = async p => { front.push(['newChat', p]) }
  let asked = 0
  const ready = () => ++asked > conf.composerAfter
  host.composer = {
    getDraft: async () => conf.draft,
    setDraft: async (id, text) => ready() && (front.push(['setDraft', id, text]), true),
    insertText: async (id, text) => ready() && (front.push(['insertText', id, text]), true),
    submit: (id, text) => ready() && (front.push(['submit', id, text]), true)
  }
  host.state = { connectionId: { get: () => conf.connection },
    focusedSessionOwner: { get: () => (conf.chatOn ? { connectionId: conf.chatOn, profile: 'garden' } : null) } }
  host.profileRoutes = async () => conf.routes
  host.retainProfile = async () => { rpc.push(['retain']); return () => rpc.push(['release']) }
  connect(host, conf, sock, (method, params) => {
    if (method === 'session.create') return { session_id: params.hidden === false ? 'visible-chat-1' : 'hidden-1' }
    if (method === 'prompt.submit') { conf.onSubmit?.(); return { admission_id: 'adm-1' } }
    if (method === 'prompt.receipt') { polls++; return conf.receipts.length > 1 ? conf.receipts.shift() : conf.receipts[0] }
    return {}
  })
  const desktop = host.requestProfile
  host.requestProfile = async (route, method, params) => {
    rpc.push([method, params, route.targetProfile, route.connectionId])
    if (conf.fail[method]) throw new Error(conf.fail[method])
    if (conf.failTimes[method] > 0) { conf.failTimes[method]--; throw new Error('socket closed') }
    try { return await desktop(route, method, params) } finally { conf.after?.(method) }
  }
}
// The backend's rules in small: one open run, cancel settles only an unclaimed run, an end sticks.
const open = r => r.state === 'queued' || r.state === 'running'
const backend = async (path, opts) => {
  const body = opts?.body
  rest.push([path, body])
  if (path === '/work-prompt') return { ok: true, profile: body.profile, prompt: 'PROMPT' }
  if (path === '/work-many') return conf.workMany
  if (path === '/work-read') return { ok: true, marked: true }
  if (path === '/act' && body.key === conf.failActKey) throw new Error('socket closed')
  if (path === '/chat-action') return conf.chat
  if (path === '/run-start') {
    conf.onStart?.()
    if (conf.startSays) return conf.startSays
    if (record && open(record)) return { ok: true, started: false, run: { ...record }, message: 'Already working on this notice.' }
    record = { id: `r${++runs}`, state: 'queued', detail: 'Starting.', profile: conf.profile || body.profile || record.profile,
      request_id: 'req1', submission_id: 'sub1', connection: body.connection, session_id: '', admission_id: '', active: true }
    return { ok: true, started: true, run: { ...record }, plan: { title: 'Inbox: Feed Watch', prompt: 'PROMPT' }, message: 'Working on it.' }
  }
  if (path === '/run-report') {
    if (conf.cancelAt && rest.filter(r => r[0] === '/run-report').length === conf.cancelAt) await backend('/run-cancel', {})
    if (open(record)) {
      if (body.sending) record.sending = true
      const { run, sending, ...set } = body
      Object.assign(record, set)
      record.active = open(record)
    }
    return { ok: true, run: { ...record } }
  }
  if (path === '/run-cancel') {
    if (open(record)) Object.assign(record, record.sending ? { cancel_requested: true } : { state: 'cancelled', active: false })
    return { ok: true, run: { ...record } }
  }
  return { ok: true }
}
let hang = true  // timers wait forever unless a test wants the loops to run
const ctx = { rest: backend, setTimeout: fn => { if (!hang) setImmediate(fn); return () => {} } }
const run = async (over, fn) => { reset(over); hang = false; const res = await fn(); await settle(); hang = true; return res }
const methods = () => rpc.map(c => c[0]).filter(m => m !== 'retain' && m !== 'release')
const states = () => rest.filter(r => r[0] === '/run-report').map(r => r[1].state).filter(Boolean)
const item = (over = {}) => ({ key: 'cron:feed-watch', count: 1, first_seen: 1000, last_seen: 1000, type: 'notice', section: 'cron', level: 'warning', state: 'notice', title: 'Feed Watch',
  text: '2 of 5 sources failed.', profile: 'garden', read: true, cleared: false, actions: [], run: null, earlier_run: null, ...over })
const END = [{ status: 'terminal', outcome: 'completed' }]

// ---- background start
out.start = await run({ receipts: [{ status: 'queued' }, { status: 'started' }, ...END] },
  () => __t.startWork(ctx, item(), { profile: 'garden', instructions: 'be brief' }))
Object.assign(out, { startRpc: rpc.filter(c => ['runtime.describe', 'session.create', 'prompt.submit'].includes(c[0])), startRest: rest[0], startFront: front,
  startStates: states(), startUnscoped: rpc.filter(c => /^(session|prompt)\./.test(c[0]) && c[1].profile !== c[2]).length,
  startHeld: [rpc.filter(c => c[0] === 'retain').length, rpc.filter(c => c[0] === 'release').length] })

// ---- who answers the capability check: the profile's own socket, or the window's socket when the profile shares it
out.startSock = sock
out.own = await run({ own: ['garden'], receipts: END }, () => __t.startWork(ctx, item(), { profile: 'garden' })); out.ownSock = sock
out.primary = await run({ primary: 'garden', receipts: END }, () => __t.startWork(ctx, item(), { profile: 'garden' })); out.primarySock = sock

// ---- double click, then a second window (its own page, same backend)
reset()
out.double = await Promise.all([1, 2].map(() => __t.startWork(ctx, item(), { profile: 'garden' })))
out.doubleSubmits = methods().filter(m => m === 'prompt.submit').length
out.second = await __t.startWork(ctx, item(), { profile: 'garden' }); out.secondNotes = notes.slice()
out.secondSubmits = methods().filter(m => m === 'prompt.submit').length
await settle()  // let the open follow loop reach its timer and park there

// ---- hosts that cannot
for (const [name, over, prep] of [['noApi', {}, () => { host.requestProfile = undefined }], ['noCap', { caps: ['event-replay-v1'] }],
  ['describeFails', { fail: { 'runtime.describe': 'boom' } }], ['noRoute', { routes: [] }],
  ['onlyElsewhere', { routes: [{ connectionId: 'c2', mode: 'local', profile: 'garden', targetProfile: 'garden' }] }], ['chatElsewhere', { chatOn: 'c2' }],
  ['otherProcess', { windowServes: ['base'] }], ['noSocket', {}, () => { host.getGateway = () => null }],
  ['moved', { after: () => { conf.connection = 'c2' } }]]) {
  reset(over); prep?.()
  const res = await __t.startWork(ctx, item(), { profile: 'garden' })
  out[name] = { unsupported: res.unsupported, why: res.why, rest: rest.length, front: front.length, sock: sock.length, sent: methods().filter(m => m !== 'runtime.describe') }
}

// ---- another machine has the same profile name: the connection the backend is on is used
await run({ receipts: END, own: ['home'], routes: [{ connectionId: 'c2', mode: 'local', profile: 'garden', targetProfile: 'garden' },
  { connectionId: 'c1', mode: 'remote', profile: 'home', targetProfile: 'garden' }] }, () => __t.startWork(ctx, item(), { profile: 'garden' }))
out.connection = [...new Set(rpc.filter(c => c[3]).map(c => c[3]))]

// ---- a run stays on the connection it was sent over
await run({ onStart: () => { conf.connection = 'c2' } }, async () => { out.movedStart = await __t.startWork(ctx, item(), { profile: 'garden' }) })
out.movedStartSent = methods().filter(m => m !== 'runtime.describe')
out.heldStart = await run({ startSays: { ok: false, started: false, message: 'Not started. It may still hold it.' } },
  () => __t.startWork(ctx, item(), { profile: 'garden', instructions: 'new words', retry: true }))
out.heldSent = methods().filter(m => m !== 'runtime.describe')
reset(); record = { id: 'away', state: 'running', sending: true, active: true, profile: 'garden', session_id: 's', admission_id: 'adm-1', connection: 'c2' }
await __t.cancelRun(ctx, { ...record }); await settle()
out.awayCancel = [methods(), record.state, notes, rest.filter(r => /Lost contact/.test(r[1]?.detail)).length]

// ---- lost answers, refusals, cancels while starting
out.lostOnce = await run({ failTimes: { 'prompt.submit': 1 }, receipts: END }, () => __t.startWork(ctx, item(), { profile: 'garden' }))
out.lostOnceIds = rpc.filter(c => c[0] === 'prompt.submit').map(c => [c[1].session_id, c[1].submission_id])
out.noAnswer = await run({ fail: { 'prompt.submit': 'socket closed' } }, () => __t.startWork(ctx, item(), { profile: 'garden' })); out.noAnswerState = record.state
out.refused = await run({ fail: { 'session.create': 'quota' } }, () => __t.startWork(ctx, item(), { profile: 'garden' })); out.refusedState = record.state
for (const at of [1, 2]) {
  const res = await run({ cancelAt: at }, () => __t.startWork(ctx, item(), { profile: 'garden' }))
  out[`cancelAt${at}`] = [!!res.cancelled, record.state, methods().includes('prompt.submit')]
}
await run({ onSubmit: () => { record.cancel_requested = true }, receipts: [{ status: 'terminal', outcome: 'interrupted' }] },
  () => __t.startWork(ctx, item(), { profile: 'garden' }))
out.cancelLate = [methods().includes('prompt.cancel'), record.state]

// ---- following: losing contact or an unknown answer is not an outcome
await run({ failTimes: { 'prompt.receipt': 2 }, receipts: [{ status: 'mystery' }, { status: 'started' }, ...END] },
  () => __t.startWork(ctx, item(), { profile: 'garden' }))
out.lostStates = states(); out.lostNotes = rest.filter(r => /Lost contact/.test(r[1]?.detail)).length

// ---- cancel and retry from the status line
reset({ receipts: [{ status: 'terminal', outcome: 'cancelled' }] }); hang = false
record = { id: 'c1', state: 'running', sending: true, active: true, profile: 'garden', session_id: 's', admission_id: 'adm-1' }
await __t.cancelRun(ctx, { ...record }); await settle(); hang = true
out.cancel = [methods(), record.state]
reset({ fail: { 'prompt.cancel': 'refused' } })
record = { id: 'c2', state: 'running', sending: true, active: true, profile: 'garden', session_id: 's', admission_id: 'adm-1' }
await __t.cancelRun(ctx, { ...record })
out.cancelRefused = [record.state, notes]; await settle()
reset(); record = { id: 'old', state: 'failed', profile: 'kitchen' }
out.retry = await __t.retryWork(ctx, item({ run: { ...record } })); out.retryBody = rest[0]
out.retryProfile = rpc.find(c => c[0] === 'prompt.submit')[1].profile; await settle()

// ---- open in new chat
out.draft = await run({ composerAfter: 2 }, () => __t.draftWork(ctx, item(), { profile: 'kitchen', instructions: 'be brief' }))
out.draftFront = front; out.draftRest = rest; out.draftRpc = rpc.length
await run({ draft: 'half a thought' }, () => __t.draftWork(ctx, item(), { profile: 'kitchen' })); out.draftKept = front.map(f => f[0])
out.draftNoBox = await run({ composerAfter: 30 }, () => __t.draftWork(ctx, item(), { profile: 'garden', instructions: '' })); out.draftNoBoxNotes = notes; out.draftNoBoxRest = rest

// ---- several notices in one new chat
out.multi = await run({ workMany: { ok: true, profile: 'garden', prompt: 'TWO NOTICES', skipped: [], notices: [
  { key: 'cron:first', count: 1, first_seen: 1000 }, { key: 'cron:second', count: 2, first_seen: 2000 }
] } }, () => __t.openManyWork(ctx, [
  { key: 'cron:first', count: 1, last_seen: 1000 }, { key: 'cron:second', count: 2, last_seen: 2000 }
], 'garden'))
out.multiFront = front; out.multiRest = rest; out.multiNotes = notes
const reachable = ['default', 'garden', 'kitchen']
out.profileNames = [
  __t.selectedProfileName([{ profile: 'garden' }, { profile: 'garden' }], reachable, 'home'),
  __t.selectedProfileName([{ profile: 'garden' }, {}], reachable, 'home'),
  __t.selectedProfileName([{ profile: 'garden' }, { profile: 'kitchen' }], reachable, 'home'),
  __t.selectedProfileName([{}], reachable, 'home'),
  __t.selectedProfileName([{ profile: 'removed' }, { profile: 'removed' }], reachable, 'home'),
  __t.selectedProfileName([{ profile: 'removed' }], [], 'home'),
]
out.selectionOrder = __t.selectedNotices([
  { key: 'cron:first', count: 1, last_seen: 1000, type: 'notice' },
  { key: 'cron:second', count: 2, last_seen: 2000, type: 'notice' },
], {
  'cron:second': { count: 2, last_seen: 2000, type: 'notice' },
  'cron:first': { count: 1, last_seen: 1000, type: 'notice' },
}, ['cron:second', 'cron:first']).map(item => item.key)
out.missingSelection = __t.selectedNotices([], {
  'cron:gone': { key: 'cron:gone', count: 4, last_seen: 4000, section: 'cron', type: 'notice', level: 'error', read: false, profile: 'garden' },
}, ['cron:gone']).map(item => item.key)
out.missingStale = __t.staleSelectedNotices([], {
  'cron:gone': { key: 'cron:gone', count: 4, last_seen: 4000, section: 'cron', type: 'notice' },
}).map(item => item.key)
out.integerSelectionOrder = __t.selectedNotices([
  { key: '10', count: 1, last_seen: 1000, type: 'notice' },
  { key: '2', count: 1, last_seen: 1000, type: 'notice' },
], {
  '10': { count: 1, last_seen: 1000, type: 'notice' },
  '2': { count: 1, last_seen: 1000, type: 'notice' },
}, ['10', '2']).map(item => item.key)
out.clearedSelection = __t.staleSelectedNotices([
  { key: 'cron:cleared', count: 1, last_seen: 1000, type: 'notice', cleared: true },
], { 'cron:cleared': { count: 1, last_seen: 1000 } }).map(item => item.key)
out.selectionReset = (() => { const values = []; __t.clearSelection(v => values.push(['selected', v]), v => values.push(['order', v])); return values })()
out.selectedActions = {}
for (const action of ['read', 'snooze', 'clear']) {
  out.selectedActions[action] = await run({}, () => __t.applySelected(ctx, [
    { key: 'cron:first', count: 1, last_seen: 1000 }, { key: 'cron:second', count: 2, last_seen: 2000 }
  ], action))
  out.selectedActions[action + 'Bodies'] = rest.map(r => r[1])
}
reset({ failActKey: 'cron:second' })
out.selectedActionFailure = await __t.applySelected(ctx, [
  { key: 'cron:first', count: 1, last_seen: 1000 }, { key: 'cron:second', count: 2, last_seen: 2000 }
], 'clear')
out.selectedActionFailureBodies = rest.map(r => r[1])

// ---- chat action
out.chat = await run({ chat: { ok: true, profile: 'kitchen', prompt: 'Review these daily skill decisions.' } }, () => __t.chatAction(ctx, item(), 'review'))
out.chatFront = front; out.chatRest = rest; out.chatRpc = rpc
let releaseHydration
const openGate = new Promise(resolve => { releaseHydration = resolve })
reset({ chat: { ok: true, profile: 'kitchen', prompt: 'Review these daily skill decisions.' }, openGate }); hang = false
const waitingChat = __t.chatAction(ctx, item(), 'review')
await settle(); out.chatBeforeHydration = front.slice()
releaseHydration(); out.chatAfterHydration = await waitingChat; await settle(); hang = true
out.chatOpenFail = await run({ chat: { ok: true, profile: 'kitchen', prompt: 'Review these daily skill decisions.' }, openFails: true },
  () => __t.chatAction(ctx, item(), 'review'))
out.chatOpenFailFront = front; out.chatOpenFailRpc = rpc
await run({ chat: { ok: false, message: 'Not enabled.' } }, () => __t.chatAction(ctx, item(), 'review')); out.chatRefused = [front, notes]

// ---- the notice and the form as drawn
const mount = (type, props) => {
  const slots = []
  return () => {
    let i = 0
    globalThis.__useState = init => {
      const n = i++
      if (!(n in slots)) slots[n] = typeof init === 'function' ? init() : init
      return [slots[n], v => { slots[n] = typeof v === 'function' ? v(slots[n]) : v }]
    }
    return type(props)
  }
}
const all = (n, keep, found = []) => {
  if (Array.isArray(n)) n.forEach(c => all(c, keep, found))
  else if (n && typeof n === 'object') { if (keep(n)) found.push(n); all(n.props?.children, keep, found) }
  return found
}
const buttons = t => all(t, n => n.type === __t.Button)
const names = t => buttons(t).map(b => b.props.children)
const press = (t, name) => buttons(t).find(b => b.props.children === name).props.onClick()
const text = n => (Array.isArray(n) ? n.map(text).join('') : n && typeof n === 'object'
  ? (typeof n.type === 'function' && n.type === __t.JsonView ? text(n.type(n.props)) : text(n.props?.children)) : n === false || n == null ? '' : String(n))
reset()
const acts = []
const draw = (over, active = 'home') => mount(__t.Item, { ctx, item: item(over), act: b => acts.push(b), busy: false, active })
globalThis.__query = ['garden']
const notice = draw()
out.itemButtons = names(notice()); press(notice(), 'Snooze 1d'); out.snoozeAct = acts.pop()
press(notice(), 'Work on it')
const formNode = all(notice(), n => n.type === __t.WorkForm)[0]
out.formOpen = !!formNode; out.formActive = formNode.props.active
out.clearedButtons = names(draw({ cleared: true })())
out.questionButtons = names(draw({ type: 'question', state: 'open', options: [] })())
const checkboxActs = []
const selectable = mount(__t.Item, { ctx, item: item(), act: b => checkboxActs.push(b), busy: false, active: 'garden',
  selected: false, onSelect: value => checkboxActs.push(['select', value.key]) })
const selectionControl = all(selectable(), n => n.type === 'input' && n.props.type === 'checkbox')[0]
selectionControl.props.onChange()
out.checkbox = [selectionControl.props['aria-label'], checkboxActs]
const mixed = draw({ actions: [{ id: 'retry', label: 'Retry job' }, { id: 'review', label: 'Review now', kind: 'chat' }] })
press(mixed(), 'Retry job'); out.fixAct = acts[0]
conf.chat = { ok: true, profile: 'kitchen', prompt: 'Review these daily skill decisions.' }
hang = false
press(mixed(), 'Review now'); await settle(); out.chatButton = [front, acts.length]

globalThis.__query = ['garden', 'kitchen']
const form = (over, active = 'home') => mount(__t.WorkForm, { ctx, item: item(over), active, close: () => { out.closed = (out.closed || 0) + 1 } })
const picked = t => all(t, n => n.type === __t.Select)[0].props.value
const hint = over => text(all(form(over)(), n => n.props?.className === 'acl-work-note'))
out.formHint = [hint(), hint({ run: { state: 'running', active: true } })]
out.pickOwn = picked(form()()); out.pickActive = picked(form({ profile: '' }, 'kitchen')()); out.pickGone = picked(form({ profile: 'removed' }, 'kitchen')())
reset(); host.requestProfile = undefined; hang = false
const cannot = form(); press(cannot(), 'Run in background'); await settle()
out.formSays = text(all(cannot(), n => n.props?.role === 'status')); out.formStill = names(cannot()); out.closedEarly = out.closed || 0
press(cannot(), 'Open in new chat'); await settle(); out.formChat = front.map(f => f[0]); out.formClosed = out.closed
// One click from the notice itself: its own profile, else default, else (no default there) the active one.
const oneClick = async (over, known, active = 'home') => {
   reset(); globalThis.__query = known; hang = false
   const t = draw(over, active); press(t(), names(t()).find(n => /^Open chat in /.test(n))); await settle()
   return [front, rest.map(r => r[0]), rpc.length, rest.filter(r => r[0] === '/work-read').map(r => r[1])]
 }
 out.oneClick = await oneClick({}, ['default', 'garden', 'kitchen'])
 out.oneClickNone = (await oneClick({ profile: '' }, ['default', 'garden', 'kitchen']))[0][0]
 out.oneClickGone = (await oneClick({ profile: 'removed' }, ['default', 'garden', 'kitchen']))[0][0]
 out.oneClickEmpty = (await oneClick({ profile: 'removed' }, [], 'kitchen'))[0][0]
globalThis.__query = ['garden', 'kitchen']
out.oneClickNoDefault = names(mount(__t.Item, { ctx, item: item({ profile: '' }), act: () => {}, busy: false, active: 'kitchen' })())[0]
globalThis.__ready = false
const loading = draw()
out.loadingDisabled = buttons(loading()).find(b => /^Open chat in /.test(b.props.children)).props.disabled
globalThis.__ready = true
globalThis.__query = ['default', 'garden', 'kitchen']
out.pickNone = picked(form({ profile: '' }, 'kitchen')())
globalThis.__query = ['garden', 'kitchen']
reset(); ctx.rest = async () => ({ ok: false, message: 'That notice was posted again since.' })
const stale = draw(); press(stale(), 'Open chat in garden'); await settle(); out.oneClickStale = [front, notes]
ctx.rest = backend; reset()
const disabled = over => buttons(form(over)()).find(b => b.props.children === 'Run in background').props.disabled
out.runDisabled = [disabled(), disabled({ run: { state: 'running', active: true } }), disabled({ run: { state: 'completed' } }), disabled({ run: { state: 'failed' } })]

const line = over => __t.RunStatus({ ctx, retry: () => {}, run: { id: 'x', profile: 'garden', detail: 'd', session_id: 's', active: false, ...over } })
out.lines = Object.fromEntries([['queued', true], ['running', true], ['completed'], ['failed'], ['cancelled']].map(([state, active]) => {
  const t = line({ state, active: !!active }); return [state, [text(all(t, n => n.type === __t.Badge)), names(t)]] }))
out.unsentLine = names(line({ state: 'failed', session_id: '' })); out.askedLine = names(line({ state: 'running', active: true, cancel_requested: true }))
reset(); press(line({ state: 'completed' }), 'Open result'); out.result = front

// ---- JSON notices
const RAW = '{"feeds_failed": ["weather-feed", "recipe-feed"], "ok": false, "jobs": [{"name": "Feed Watch", "tries": 3}], "note": null}'
const formatted = draw({ text: RAW })
out.jsonClosed = text(all(formatted(), n => n.type === __t.JsonView)); out.jsonRawFirst = text(formatted()).includes(RAW)
all(formatted(), n => n.props?.role === 'button')[0].props.onClick()
out.jsonOpen = text(all(formatted(), n => n.type === __t.JsonView))
press(formatted(), 'Show raw text'); out.jsonRaw = text(formatted()).includes(RAW)
out.notJson = ['plain', '{broken', '"text"', '12', '', null].map(t => __t.parseJson(t))
console.log(JSON.stringify(out))
process.exit(0)
"""


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("work")
    names = [n.strip() for n in re.search(r"import\s*\{([^}]*)\}\s*from\s*'@hermes/plugin-sdk'", SRC).group(1).split(",") if n.strip()]
    special = {"atom": "v => { let x = v; return { get: () => x, set: n => { x = n } } }", "host": "{}",
               "queryClient": "{ invalidateQueries() {} }", "useQuery": "() => ({ data: globalThis.__query, isSuccess: globalThis.__ready !== false })",
               "KANBAN_CARD_AREAS": "{ badges: 'b' }"}
    (tmp / "sdk.mjs").write_text("\n".join(f"export const {n} = {special.get(n) or f'function {n}() {{ return null }}'}" for n in names))
    (tmp / "react.mjs").write_text("export const useState = v => globalThis.__useState(v)")
    (tmp / "jsx.mjs").write_text("export const jsx = (type, props, key) => ({ type, props, key }); export const jsxs = jsx")
    source = (SRC.replace("'@hermes/plugin-sdk'", "'./sdk.mjs'").replace("from 'react'", "from './react.mjs'")
              .replace("'react/jsx-runtime'", "'./jsx.mjs'"))
    (tmp / "plugin.mjs").write_text(source + "\nexport const __t = { startWork, retryWork, draftWork, chatAction, cancelRun, "
                                    "parseJson, JsonView, RunStatus, WorkForm, Item, Button, Badge, Select, openManyWork, applySelected, selectedProfileName, selectedNotices, staleSelectedNotices, clearSelection }\n", encoding="utf-8")
    shutil.copy(Path(__file__).with_name("desktop_gateway.mjs"), tmp)
    (tmp / "run.mjs").write_text(HARNESS, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp, text=True, capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_background_start_is_detached_and_names_its_profile(page):
    assert page["start"] == {"ok": True, "started": True} and page["startFront"] == []
    describe, create, submit = page["startRpc"]
    assert describe[:2] == ["runtime.describe", {}]
    assert create[1] == {"request_id": "req1", "source": "tool", "hidden": True, "title": "Inbox: Feed Watch", "profile": "garden"}
    assert submit[1] == {"session_id": "hidden-1", "text": "PROMPT", "submission_id": "sub1", "profile": "garden"}
    assert page["startUnscoped"] == 0 and page["startHeld"] == [1, 1]
    assert page["startStates"] == ["running", "queued", "running", "completed"]
    # Only the notice's identity, the profile and the owner's words leave the page.
    assert page["startRest"] == ["/run-start", {"key": "cron:feed-watch", "count": 1, "profile": "garden",
                                                "instructions": "be brief", "retry": False, "connection": "c1"}]


def test_selected_notice_missing_from_current_results_is_reported_and_kept_for_backend_validation(page):
    assert page["missingSelection"] == ["cron:gone"]
    assert page["missingStale"] == ["cron:gone"]


def test_successful_multi_open_clears_selection_and_its_order():
    assert "if (result.ok) clearSelection(setSelected, setSelectionOrder)" in SRC
    assert "if (result.ok) setSelected({})" not in SRC


def test_unselect_button_clears_selection_and_its_order():
    assert "onClick: () => clearSelection(setSelected, setSelectionOrder), children: 'Unselect'" in SRC


def test_a_profile_on_the_shared_socket_is_checked_on_that_socket(page):
    # Desktop adds the profile to the first ask and the gateway refuses it, so the window's socket is asked without one;
    # it must also serve the profile, or its answer says nothing about the run's gateway.
    assert page["startSock"] == [["runtime.describe", {}], ["session.list", {"limit": 1, "profile": "garden"}]]
    assert page["own"]["ok"] and page["ownSock"] == [] and page["primary"]["ok"] and page["primarySock"] == []


def test_a_double_click_or_second_window_starts_nothing_more(page):
    assert [r["ok"] for r in page["double"]] == [True, False] and page["doubleSubmits"] == 1
    assert page["second"] == {"ok": True, "started": False} and page["secondSubmits"] == 1
    assert "Already working on this notice." in page["secondNotes"]


@pytest.mark.parametrize("name", ["noApi", "noCap", "describeFails", "noRoute", "onlyElsewhere", "chatElsewhere", "otherProcess", "noSocket", "moved"])
def test_a_host_that_cannot_run_in_the_background_says_so_and_leaves_no_run(page, name):
    got = page[name]
    assert got["unsupported"] is True and got["why"]
    assert (got["rest"], got["front"], got["sent"]) == (0, 0, [])


@pytest.mark.parametrize("name, error", [("describeFails", "boom"), ("otherProcess", "profile_mismatch"),
                                         ("noSocket", "invalid_params"), ("moved", "invalid_params")])
def test_a_failed_check_names_the_real_error(page, name, error):
    assert page[name]["why"] == f"The gateway did not describe its capabilities, so nothing was started ({error})."
    assert name != "moved" or page[name]["sock"] == 0  # another connection is never asked


def test_the_form_offers_a_new_chat_when_the_background_is_missing(page):
    assert "cannot run work in the background" in page["formSays"] and "open it in a new chat" in page["formSays"]
    assert "Open in new chat" in page["formStill"] and page["closedEarly"] == 0
    assert page["formChat"] == ["newChat", "setDraft"] and page["formClosed"] == 1


def test_the_run_goes_to_the_connection_the_inbox_is_on(page):
    assert page["connection"] == ["c1"]


def test_a_run_is_never_sent_followed_or_cancelled_over_another_connection(page):
    assert page["movedStart"]["ok"] is False and "another connection" in page["movedStart"]["why"] and page["movedStartSent"] == []
    calls, state, notes, lost = page["awayCancel"]
    assert (calls, state, lost) == ([], "running", 0) and "another connection" in notes[0]


def test_a_refused_retry_sends_nothing_and_says_why(page):
    assert page["heldStart"] == {"ok": False, "why": "Not started. It may still hold it."} and page["heldSent"] == []


def test_a_lost_answer_is_asked_again_under_the_same_ids(page):
    assert page["lostOnce"]["ok"] and page["lostOnceIds"] == [["hidden-1", "sub1"]] * 2
    assert not page["noAnswer"]["ok"] and "never sent twice" in page["noAnswer"]["why"] and page["noAnswerState"] == "failed"
    assert "quota" in page["refused"]["why"] and page["refusedState"] == "failed"


def test_cancel_works_at_every_point(page):
    assert page["cancelAt1"] == page["cancelAt2"] == [True, "cancelled", False]  # before the send: never submitted
    assert page["cancelLate"] == [True, "cancelled"]
    assert page["cancel"] == [["prompt.cancel", "prompt.receipt"], "cancelled"]
    assert page["cancelRefused"][0] == "running" and "could not be stopped" in page["cancelRefused"][1][0]


def test_losing_contact_is_not_an_outcome(page):
    assert page["lostNotes"] == 1 and page["lostStates"] == ["running", "running", "completed"]


def test_retry_repeats_the_last_attempt(page):
    assert page["retry"]["ok"] and page["retryProfile"] == "kitchen"
    assert page["retryBody"] == ["/run-start", {"key": "cron:feed-watch", "count": 1, "connection": "c1", "retry": True}]


def test_open_in_new_chat_marks_the_notice_read_only_after_the_chat_opens(page):
    assert page["draft"] == {"ok": True} and page["draftRpc"] == 0
    assert page["draftFront"] == [["newChat", "kitchen"], ["setDraft", "new", "PROMPT"]]
    assert page["draftRest"] == [["/work-prompt", {"key": "cron:feed-watch", "count": 1, "profile": "kitchen", "instructions": "be brief"}],
                                ["/work-read", {"key": "cron:feed-watch", "count": 1, "first_seen": 1000}]]
    assert page["draftKept"] == ["newChat", "insertText"]  # text already waiting there is kept
    assert page["draftNoBox"] == {"ok": False} and "did not answer" in page["draftNoBoxNotes"][0]
    assert [r[0] for r in page["draftNoBoxRest"]] == ["/work-prompt"]


def test_batch_chat_profile_falls_back_as_one_notice_does_and_a_mix_opens_in_the_active_one(page):
    assert page["profileNames"] == ["garden", "home", "home", "default", "default", "home"]
    assert page["selectionOrder"] == ["cron:second", "cron:first"]
    assert page["integerSelectionOrder"] == ["10", "2"]
    assert page["clearedSelection"] == ["cron:cleared"]
    assert page["selectionReset"] == [["selected", {}], ["order", []]]


def test_several_selected_notices_open_one_chat_with_one_draft_and_mark_only_them_read(page):
    assert page["multi"] == {"ok": True}
    assert page["multiFront"] == [["newChat", "garden"], ["setDraft", "new", "TWO NOTICES"]]
    assert page["multiRest"] == [
        ["/work-many", {"notices": [
            {"key": "cron:first", "count": 1, "last_seen": 1000},
            {"key": "cron:second", "count": 2, "last_seen": 2000}], "profile": "garden"}],
        ["/work-read", {"key": "cron:first", "count": 1, "first_seen": 1000}],
        ["/work-read", {"key": "cron:second", "count": 2, "first_seen": 2000}],
    ]
    for action in ('read', 'snooze', 'clear'):
        assert page['selectedActions'][action] == {'skipped': 0, 'failed': []}
        assert page['selectedActions'][action + 'Bodies'] == [
            {'key': 'cron:first', 'count': 1, 'last_seen': 1000, 'action': action},
            {'key': 'cron:second', 'count': 2, 'last_seen': 2000, 'action': action},
        ]
    assert page['selectedActionFailure'] == {
        'skipped': 0, 'failed': [{'key': 'cron:second', 'count': 2, 'last_seen': 2000}]}
    assert page['selectedActionFailureBodies'] == [
        {'key': 'cron:first', 'count': 1, 'last_seen': 1000, 'action': 'clear'},
        {'key': 'cron:second', 'count': 2, 'last_seen': 2000, 'action': 'clear'},
    ]


def test_a_chat_action_waits_for_session_hydration_before_submitting(page):
    opening = ["openSession", "visible-chat-1", "kitchen", {"profile": "kitchen", "awaitHydration": True, "expectHistory": False}]
    assert page["chatBeforeHydration"] == [opening]
    assert page["chatAfterHydration"] == {"ok": True}
    assert page["chatFront"][-1] == ["submit", "visible-chat-1", "Review these daily skill decisions."]


def test_a_chat_action_submits_once_to_its_created_profile_session(page):
    front = [["openSession", "visible-chat-1", "kitchen", {"profile": "kitchen", "awaitHydration": True, "expectHistory": False}], ["submit", "visible-chat-1", "Review these daily skill decisions."]]
    assert page["chat"] == {"ok": True} and page["chatFront"] == front
    creates = [call for call in page["chatRpc"] if call[0] == "session.create"]
    assert creates == [["session.create", {"source": "tool", "hidden": False, "title": "Inbox: Feed Watch", "profile": "kitchen"}, "kitchen", "c1"]]
    assert [call for call in page["chatFront"] if call[0] == "submit"] == [["submit", "visible-chat-1", "Review these daily skill decisions."]]
    assert [call for call in page["chatFront"] if call[0] == "submit" and call[1] == "new"] == []
    assert page["chatRest"] == [["/chat-action", {"key": "cron:feed-watch", "count": 1, "action": "review"}]]
    assert page["chatOpenFail"] == {"ok": False} and page["chatOpenFailFront"] == [["openSession", "visible-chat-1", "kitchen", {"profile": "kitchen", "awaitHydration": True, "expectHistory": False}]]
    assert not [call for call in page["chatOpenFailRpc"] if call[0] == "prompt.submit"]
    assert page["chatRefused"] == [[], ["Not enabled."]]
    assert page["chatButton"] == [front, 1]  # the button does not also run a fix
    assert page["fixAct"] == {"key": "cron:feed-watch", "action": "fix", "count": 1, "last_seen": 1000, "fix": "retry"}


def test_every_uncleared_notice_offers_it(page):
    assert page["itemButtons"] == ["Open chat in garden", "Work on it", "Mark unread", "Snooze 1d", "Clear"] and page["formOpen"] and page["formActive"] == "home"
    assert page["snoozeAct"] == {"key": "cron:feed-watch", "action": "snooze", "count": 1, "last_seen": 1000}
    assert page["clearedButtons"] == [] and "Work on it" not in page["questionButtons"]
    assert page["checkbox"] == ["Select Feed Watch for bulk action", [["select", "cron:feed-watch"]]]
    assert (page["pickOwn"], page["pickActive"], page["pickGone"]) == ("garden", "kitchen", "kitchen")
    assert page["runDisabled"] == [False, True, True, False]
    assert "marked read when the background run starts" in page["formHint"][0] and page["formHint"][1] == "Already working on this notice."


def test_one_click_opens_a_chat_where_the_notice_came_from(page):
    assert page["oneClick"] == [[["newChat", "garden"], ["setDraft", "new", "PROMPT"]], ["/work-prompt", "/work-read"], 0,
                                [{"key": "cron:feed-watch", "count": 1, "first_seen": 1000}]]
    assert page["oneClickNone"] == page["oneClickGone"] == ["newChat", "default"] and page["pickNone"] == "default"
    assert page["oneClickEmpty"] == ["newChat", "kitchen"]
    assert page["oneClickNoDefault"] == "Open chat in kitchen" and page["loadingDisabled"] is True
    assert page["oneClickStale"] == [[], ["That notice was posted again since."]]


def test_the_status_line(page):
    assert page["lines"] == {"queued": ["Working", ["Cancel"]], "running": ["Working", ["Cancel"]],
                             "completed": ["Finished", ["Open result"]], "failed": ["Failed", ["Open result", "Retry"]],
                             "cancelled": ["Cancelled", ["Open result", "Retry"]]}
    assert page["unsentLine"] == ["Retry"] and page["askedLine"] == []
    assert page["result"] == [["openSession", "s", "garden", {"profile": "garden"}]]


def test_json_is_readable_and_the_raw_text_stays_available(page):
    assert "Feeds failed: weather-feed, recipe-feed" in page["jsonClosed"] and "Ok: no" in page["jsonClosed"]
    assert "Tries: 3" in page["jsonOpen"] and "Note: none" in page["jsonOpen"]
    assert page["jsonRawFirst"] is False and page["jsonRaw"] is True
    assert page["notJson"] == [None] * 6
