// Advanced Clarify Inbox: every open question, skill proposal and cron failure in one Desktop page, answered
// with the same buttons as Telegram. Data and answers go through this plugin's backend
// (dashboard/plugin_api.py at /api/plugins/advanced-clarify/), which uses the Telegram answer path, so an
// answer here also edits the Telegram message and carries back to Kanban cards.
import {
  Badge, Button, EmptyState, ErrorState, GlyphSpinner, host, KANBAN_CARD_AREAS, PALETTE_AREA, queryClient,
  relativeTime, ROUTES_AREA, SegmentedControl, SIDEBAR_NAV_AREA, Textarea, useMutation, useQuery
} from '@hermes/plugin-sdk'
import { useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'advanced-clarify'
const PATH = '/inbox'
const EVENT = `plugin.${ID}.inbox.changed`
const KEY = [ID, 'inbox']
const POLL_MS = 15_000

// Disk plugins are not scanned by Tailwind: layout lives here, colors come from theme variables only.
const CSS = `
.acl-inbox{height:100%;overflow-y:auto;padding:20px 24px 32px;color:var(--ui-text-primary)}
.acl-inbox-inner{max-width:760px;margin:0 auto;display:flex;flex-direction:column;gap:16px}
.acl-inbox-head{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.acl-inbox-title{font-size:15px;font-weight:600;margin:0}
.acl-inbox-sub{font-size:12px;color:var(--ui-text-tertiary);flex:1;min-width:120px}
.acl-inbox-list{display:flex;flex-direction:column}
.acl-item{padding:14px 0;border-top:1px solid var(--ui-stroke-secondary);display:flex;flex-direction:column;gap:6px}
.acl-item:first-child{border-top:none;padding-top:4px}
.acl-item[data-state=acked],.acl-item[data-state=answered],.acl-item[data-state=resolved]{opacity:.72}
.acl-item-top{display:flex;align-items:baseline;gap:8px;min-width:0}
.acl-item-title{font-size:13px;font-weight:600;line-height:18px;min-width:0;overflow-wrap:anywhere}
.acl-item-meta{font-size:11px;color:var(--ui-text-tertiary);display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.acl-item-text{font-size:12px;line-height:18px;color:var(--ui-text-secondary);white-space:pre-wrap;overflow-wrap:anywhere}
.acl-item-why{font-size:12px;line-height:18px;color:var(--ui-text-secondary)}
.acl-item-why b{font-weight:600;color:var(--ui-text-primary)}
.acl-item-status{font-size:12px;color:var(--ui-text-secondary)}
.acl-actions{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:4px}
.acl-actions-sep{width:1px;align-self:stretch;background:var(--ui-stroke-secondary);margin:0 2px}
.acl-revise{display:flex;flex-direction:column;gap:6px;margin-top:4px}
.acl-revise-row{display:flex;gap:6px;justify-content:flex-end}
.acl-inbox-foot{font-size:11px;color:var(--ui-text-quaternary)}
`

const STATE_LINE = {
  snoozed: item => `Snoozed until ${new Date((item.snooze_until || 0) * 1000).toLocaleString()}`,
  acked: () => 'Acknowledged. Repeats only update the message.',
  answered: item => (item.revised ? `Revised: ${item.answer}` : `Answered: ${item.answer}`),
  resolved: item => `Resolved${item.note ? `: ${item.note}` : ''}`
}

function ago(seconds) {
  return seconds ? relativeTime(seconds * 1000) : ''
}

function Meta({ item }) {
  const bits = [item.profile, item.source && item.source !== item.kind ? item.source : '',
    item.count > 1 ? `seen ${item.count}x` : '', ago(item.last_seen)].filter(Boolean)
  return jsxs('div', { className: 'acl-item-meta', children: [
    jsx(Badge, { variant: item.state === 'open' ? 'warn' : 'muted', size: 'xs', children: item.kind_label }),
    jsx('span', { children: bits.join(' · ') }),
    item.task && jsx(Button, { variant: 'link', size: 'inline', onClick: () => host.navigate('/kanban'),
      children: `card ${item.task}` })
  ] })
}

function Item({ item, act, busy }) {
  const [revising, setRevising] = useState(false)
  const [text, setText] = useState('')
  const answerable = item.state === 'open' || item.state === 'snoozed'
  const send = (action, extra) => act({ key: item.key, action, count: item.count, ...extra })
  const options = [...item.options].sort((a, b) => Number(b.recommended) - Number(a.recommended))

  return jsxs('article', { className: 'acl-item', 'data-state': item.state, children: [
    jsx('div', { className: 'acl-item-top', children: jsx('h3', { className: 'acl-item-title', children: item.title }) }),
    jsx(Meta, { item }),
    item.text && jsx('div', { className: 'acl-item-text', children: item.text }),
    item.why && jsxs('div', { className: 'acl-item-why', children: [jsx('b', { children: 'Why ' }), item.why] }),
    item.need && jsxs('div', { className: 'acl-item-why', children: [jsx('b', { children: 'Needed ' }), item.need] }),
    !answerable || item.state === 'snoozed'
      ? jsx('div', { className: 'acl-item-status', children: (STATE_LINE[item.state] || (() => ''))(item) })
      : null,
    answerable && !revising && jsxs('div', { className: 'acl-actions', children: [
      ...options.map(o => jsx(Button, {
        key: o.action, size: 'sm', variant: o.recommended ? 'default' : 'outline', disabled: busy,
        title: o.description || undefined, onClick: () => send(o.action), children: o.label
      })),
      options.length > 0 && jsx('span', { className: 'acl-actions-sep', 'aria-hidden': true }),
      item.state === 'open' && jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => send('s'),
        children: 'Snooze 1d' }),
      jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => send('a'), children: 'Ack' }),
      jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => setRevising(true), children: 'Revise' })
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
    ] })
  ] })
}

function InboxPage({ ctx }) {
  const [view, setView] = useState('waiting')
  const all = view === 'all'
  const query = useQuery({
    queryKey: [...KEY, all],
    queryFn: () => ctx.rest(`/items?all=${all ? 'true' : 'false'}`),
    refetchInterval: POLL_MS
  })
  const mutation = useMutation({
    mutationFn: body => ctx.rest('/act', { method: 'POST', body }),
    onSuccess: res => {
      host.notify({ kind: res?.ok ? 'success' : 'info', message: res?.message || 'Done.' })
      queryClient.invalidateQueries({ queryKey: KEY })
    },
    onError: err => host.notifyError(err, 'Could not answer')
  })

  const data = query.data
  const items = data?.items || []
  const head = jsxs('header', { className: 'acl-inbox-head', children: [
    jsx('h2', { className: 'acl-inbox-title', children: 'Inbox' }),
    jsx('span', { className: 'acl-inbox-sub', children: data ? `${data.open} waiting` : '' }),
    query.isFetching && jsx(GlyphSpinner, { ariaLabel: 'Refreshing' }),
    jsx(SegmentedControl, { value: view, onChange: setView,
      options: [{ id: 'waiting', label: 'Waiting' }, { id: 'all', label: 'All' }] })
  ] })

  let body
  if (query.isError) {
    body = jsx(ErrorState, { title: 'Inbox unavailable',
      description: 'Enable advanced-clarify for this agent (plugins.enabled) and restart its gateway.' })
  } else if (!data) {
    body = jsx(GlyphSpinner, { ariaLabel: 'Loading' })
  } else if (items.length === 0) {
    body = jsx(EmptyState, { title: 'Nothing waiting',
      description: 'Questions from Kanban workers, cron failures and skill proposals show up here.' })
  } else {
    body = jsx('div', { className: 'acl-inbox-list', children: items.map(item =>
      jsx(Item, { item, busy: mutation.isPending, act: body => mutation.mutate(body) }, `${item.key}:${item.count}`)) })
  }

  const foot = data && (data.spooled > 0 || !data.delivering) && jsx('div', { className: 'acl-inbox-foot', children: [
    data.spooled > 0 ? `${data.spooled} more waiting for the gateway to pick up.` : '',
    !data.delivering ? ' Telegram delivery is not running in this process; answers apply on its next pass.' : ''
  ].join('').trim() })

  return jsx('div', { className: 'acl-inbox', children: jsxs('div', { className: 'acl-inbox-inner',
    children: [head, body, foot] }) })
}

export default {
  id: ID,
  name: 'Advanced Clarify Inbox',
  description: 'Open questions, skill proposals and cron failures in one page, answered like the Telegram buttons.',
  defaultEnabled: false,
  register(ctx) {
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    ctx.onDispose(() => style.remove())

    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: PATH }, render: () => jsx(InboxPage, { ctx }) },
      // Kanban's own row is order 50: the Inbox sits right under it.
      { id: 'nav', area: SIDEBAR_NAV_AREA, order: 51, data: { path: PATH, label: 'Inbox', codicon: 'inbox' } },
      { id: 'open', area: PALETTE_AREA, data: { id: `${ID}.open`, label: 'Open Inbox',
        keywords: ['inbox', 'clarify', 'questions', 'skill review', 'cron'], run: () => host.navigate(PATH) } }
    ])

    // "Needs you" on Kanban cards whose worker is waiting on an open question. decorate() must stay a pure
    // lookup, so the set is refreshed here and the contribution re-registered when it changes.
    let tasks = new Set()
    let disposeBadge = () => {}
    const paint = () => {
      disposeBadge()
      const open = tasks
      disposeBadge = ctx.register({ id: 'needs-you', area: KANBAN_CARD_AREAS.badges, data: {
        decorate: card => (open.has(card.id) && card.status === 'blocked'
          ? { label: 'Needs you', tone: 'orange', tooltip: 'Its question is waiting in the Inbox.' } : null)
      } })
    }
    const refresh = async () => {
      try {
        const res = await ctx.rest('/items')
        const next = new Set(res?.tasks || [])
        if (next.size !== tasks.size || [...next].some(t => !tasks.has(t))) {
          tasks = next
          paint()
        }
      } catch {
        // Backend off for this agent: no badges, nothing to report.
      }
    }
    paint()
    void refresh()
    ctx.setInterval(refresh, 60_000)
    ctx.onEvent(EVENT, () => {
      queryClient.invalidateQueries({ queryKey: KEY })
      void refresh()
    })
    ctx.onDispose(() => disposeBadge())
  }
}
