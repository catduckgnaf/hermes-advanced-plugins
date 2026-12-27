// Advanced Sidebar: extra panels for the Hermes Desktop sidebar. The first is Recent chats, one flat list of
// active and recent chats across every profile, docked above the built-in Chats panel. It reads, lists and opens
// chats, and never changes one. Two views, switched from the panel header or Ctrl+K: compact (default) and inbox
// (latest message).
import { Codicon, host, PALETTE_AREA, PANES_AREA, profileColor, queryClient, useQuery, useValue } from '@hermes/plugin-sdk'
import { useSyncExternalStore } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'advanced-sidebar'
// Each refresh costs the gateway about 0.26 s of CPU, so poll; do not refresh on every sessions.changed event.
const POLL_MS = 15_000
const FETCH_LIMIT = 60
// Older chats are left out entirely, unless they are working or waiting on an answer.
const MAX_AGE_HOURS = 24
const SNIPPET_CHARS = 240
// Background work, not chats the user started. Same idea as the built-in sidebar's own exclusions.
const EXCLUDED = ['acp', 'cron', 'kanban', 'oneshot', 'subagent', 'tool']
const WORKING = new Set(['starting', 'working', 'streaming', 'resuming'])

const CSS = `
.advanced-sidebar{display:flex;flex-direction:column;height:100%;min-height:0;font-size:13px;color:var(--ui-text-primary)}
.advanced-sidebar-head{display:flex;align-items:center;gap:8px;padding:8px 12px 4px;font-size:11px;font-weight:600;color:var(--ui-text-tertiary)}
.advanced-sidebar-head>:first-child{flex:1}
.advanced-sidebar-toggle{display:inline-flex;align-items:center;gap:4px;padding:2px 6px;border:0;border-radius:5px;background:transparent;color:inherit;font-size:11px;cursor:pointer}
.advanced-sidebar-toggle:hover,.advanced-sidebar-toggle:focus-visible{background:color-mix(in srgb,currentColor 12%,transparent)}
.advanced-sidebar-toggle[aria-pressed=true]{background:color-mix(in srgb,currentColor 18%,transparent);color:var(--ui-text-primary)}
.advanced-sidebar-list{flex:1;min-height:0;overflow-y:auto;padding:0 6px 8px}
.advanced-sidebar-row{display:flex;align-items:center;gap:8px;width:100%;padding:5px 6px;border:0;border-radius:6px;background:transparent;color:inherit;text-align:left;cursor:pointer}
.advanced-sidebar-row:hover,.advanced-sidebar-row:focus-visible{background:color-mix(in srgb,currentColor 8%,transparent)}
.advanced-sidebar-row[aria-current=page]{background:color-mix(in srgb,currentColor 13%,transparent)}
.advanced-sidebar-dot{flex:none;width:7px;height:7px;border-radius:50%;background:color-mix(in srgb,currentColor 22%,transparent)}
.advanced-sidebar-dot[data-state=working]{background:#3b82f6;animation:advanced-sidebar-pulse 1.4s ease-in-out infinite}
.advanced-sidebar-dot[data-state=waiting]{background:#f59e0b}
.advanced-sidebar-title{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.advanced-sidebar-profile{flex:none;max-width:84px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px}
.advanced-sidebar-age{flex:none;min-width:24px;text-align:right;font-size:11px;color:var(--ui-text-tertiary)}
.advanced-sidebar-card{align-items:flex-start;padding:8px 6px;border-radius:0;border-bottom:1px solid color-mix(in srgb,currentColor 12%,transparent)}
.advanced-sidebar-card .advanced-sidebar-dot{margin-top:6px}
.advanced-sidebar-body{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}
.advanced-sidebar-line{display:flex;align-items:baseline;gap:8px;min-width:0}
.advanced-sidebar-card .advanced-sidebar-title{font-weight:600}
.advanced-sidebar-snippet{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere;font-size:12px;line-height:1.4;color:var(--ui-text-secondary)}
.advanced-sidebar-state{font-size:11px;color:var(--ui-text-tertiary)}
.advanced-sidebar-note{padding:8px 12px;font-size:12px;color:var(--ui-text-tertiary)}
/* Hide the built-in Chats panel only where it is stacked under this one, so there is always a sidebar.
   It stays mounted: the column keeps its width and Ctrl+N keeps working. */
html[data-advanced-sidebar-hide-chats] [data-tree-split].flex-col>div:has(>[data-tree-group] .advanced-sidebar)~div:has(>[data-tree-group] .portal-sidebar){display:none!important}
html[data-advanced-sidebar-hide-chats] [data-tree-split].flex-col>div:has(>[data-tree-group] .advanced-sidebar):has(~div>[data-tree-group] .portal-sidebar){flex:1 1 0px!important;max-height:none!important}
@keyframes advanced-sidebar-pulse{50%{opacity:.35}}
@media (prefers-reduced-motion:reduce){.advanced-sidebar-dot{animation:none!important}}
`

const age = seconds => {
  const s = Math.max(0, Date.now() / 1000 - (seconds || 0))
  if (s < 60) return 'now'
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
}

const idsOf = row => [row.id, row._lineage_root_id, ...(row._lineage_ids || [])].filter(Boolean)

// Waiting on an answer first, then working, then everything else; newest first inside each group.
export function arrange(rows, live) {
  const status = new Map((live || []).map(item => [item.session_key, item.status]))
  const rank = { waiting: 0, working: 1, idle: 2 }
  return rows
    .filter(row => !row.hidden && !EXCLUDED.includes(row.source))
    .map(row => {
      const found = idsOf(row).map(id => status.get(id)).find(Boolean)
      const state = found === 'waiting' ? 'waiting' : WORKING.has(found) ? 'working' : 'idle'
      return { row, state }
    })
    .filter(({ row, state }) => state !== 'idle' || Date.now() / 1000 - (row.last_active || 0) < MAX_AGE_HOURS * 3600)
    .sort((a, b) => rank[a.state] - rank[b.state] || (b.row.last_active || 0) - (a.row.last_active || 0))
}

const textOf = content => typeof content === 'string' ? content
  : Array.isArray(content) ? content.map(part => typeof part === 'string' ? part : part?.text || '').join(' ') : ''

// One plain line: injected context blocks and Markdown marks are noise in a preview.
const plain = text => text
  .replace(/<(memory-context|system-reminder)>[\s\S]*?(<\/\1>|$)/g, ' ')
  .replace(/```\w*/g, ' ')
  .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
  .replace(/^\s*(#{1,6}|>|[-*+])\s+/gm, '')
  .replace(/\*\*|`/g, '')
  .replace(/\s+/g, ' ').trim()

// The newest message with words in it, skipping tool calls and tool output.
export function latestText(messages) {
  for (const message of [...(messages || [])].reverse()) {
    if (message.role !== 'user' && message.role !== 'assistant') continue
    const text = plain(textOf(message.content))
    if (text) return `${message.role === 'user' ? 'You: ' : ''}${text.slice(0, SNIPPET_CHARS)}`
  }
  return ''
}

const api = (connectionId, path) =>
  window.hermesDesktop.api({ ...(connectionId ? { connectionId } : {}), path, timeoutMs: 60_000 })

async function load(connectionId) {
  const query = new URLSearchParams({
    limit: String(FETCH_LIMIT), offset: '0', min_messages: '1', archived: 'exclude', order: 'recent',
    profile: 'all', exclude_sources: EXCLUDED.join(',')
  })
  // The SDK's own list call sorts by creation date and cannot exclude sources, so this uses the
  // same bridge and endpoint as the built-in sidebar.
  const [list, live] = await Promise.all([
    api(connectionId, `/api/profiles/sessions?${query}`),
    host.request('session.active_list', {}).catch(() => null)
  ])
  return arrange(Array.isArray(list?.sessions) ? list.sessions : [], live?.sessions)
}

async function loadLatest(connectionId, row) {
  const query = new URLSearchParams({
    profile: row.profile || 'default', limit: '12', order: 'latest', inline_images: 'false', tool_preview_chars: '200'
  })
  return latestText((await api(connectionId, `/api/sessions/${encodeURIComponent(row.id)}/messages?${query}`))?.messages)
}

// The view choices: saved on this PC, shared by the header buttons and the palette commands.
let storage = null
let inbox = false
let hideChats = false // the built-in Chats panel stays visible until the user hides it
const listeners = new Set()
const setInbox = value => {
  inbox = value
  storage?.set('inbox', value)
  listeners.forEach(listener => listener())
}
const applyHideChats = () => document.documentElement.toggleAttribute('data-advanced-sidebar-hide-chats', hideChats)
const setHideChats = value => {
  hideChats = value
  storage?.set('hideChats', value)
  applyHideChats()
  listeners.forEach(listener => listener())
}
const useChoice = read => useSyncExternalStore(listener => {
  listeners.add(listener)
  return () => listeners.delete(listener)
}, read)

const describe = ({ row, state }) => {
  const title = row.title || row.preview || 'Untitled chat'
  const profile = row.profile || 'default'
  return { title, profile, label: state === 'waiting' ? 'needs your answer' : state === 'working' ? 'working' : age(row.last_active) }
}

const rowProps = (item, focused, open) => {
  const { title, profile, label } = describe(item)
  return {
    type: 'button', title: `${title}\n${profile}, ${label}`, onClick: () => open(item.row),
    'aria-label': `${title}, ${profile}, ${label}`, 'aria-current': idsOf(item.row).includes(focused) ? 'page' : undefined
  }
}

const dot = state => jsx('span', { className: 'advanced-sidebar-dot', 'data-state': state })
const profileTag = profile => jsx('span', { className: 'advanced-sidebar-profile', style: { color: profileColor(profile) || undefined }, children: profile })
const ageTag = row => jsx('span', { className: 'advanced-sidebar-age', children: age(row.last_active) })

function CompactRow({ item, focused, open }) {
  const { title, profile } = describe(item)
  return jsxs('button', { ...rowProps(item, focused, open), className: 'advanced-sidebar-row', children: [
    dot(item.state), jsx('span', { className: 'advanced-sidebar-title', children: title }), profileTag(profile), ageTag(item.row)
  ] })
}

function InboxRow({ item, focused, open, connectionId }) {
  const { row, state } = item
  const { title, profile, label } = describe(item)
  // Keyed by activity, so an unchanged chat is read once and never again.
  const latest = useQuery({
    queryKey: [`${ID}-latest`, connectionId || 'default', profile, row.id, row.last_active],
    queryFn: () => loadLatest(connectionId, row), staleTime: Infinity, retry: 1, placeholderData: previous => previous
  })
  const snippet = latest.data || (latest.isPending ? 'Loading…' : latest.isError ? 'Could not load the latest message.' : plain(row.preview || ''))
  return jsxs('button', { ...rowProps(item, focused, open), className: 'advanced-sidebar-row advanced-sidebar-card', children: [
    dot(state),
    jsxs('span', { className: 'advanced-sidebar-body', children: [
      jsxs('span', { className: 'advanced-sidebar-line', children: [jsx('span', { className: 'advanced-sidebar-title', children: title }), ageTag(row)] }),
      jsx('span', { className: 'advanced-sidebar-snippet', children: snippet }),
      jsxs('span', { className: 'advanced-sidebar-line', children: [
        profileTag(profile), state === 'idle' ? null : jsx('span', { className: 'advanced-sidebar-state', children: label })
      ] })
    ] })
  ] })
}

function RecentPane() {
  const connectionId = useValue(host.state.connectionId)
  const focused = useValue(host.state.focusedStoredSessionId)
  const inboxOn = useChoice(() => inbox)
  const chatsHidden = useChoice(() => hideChats)
  const query = useQuery({
    queryKey: [ID, connectionId || 'default'], queryFn: () => load(connectionId), refetchInterval: POLL_MS, retry: 1
  })
  const items = query.data || []
  const open = row => host.openSession(row.id, { profile: row.profile || 'default' })
    .catch(error => host.notify({ kind: 'error', message: `Could not open that chat: ${error?.message || error}` }))
  const newChat = () => host.newChat()
    .catch(error => host.notify({ kind: 'error', message: `Could not start a chat: ${error?.message || error}` }))
  const Row = inboxOn ? InboxRow : CompactRow

  return jsxs('div', { className: 'advanced-sidebar', children: [
    jsxs('div', { className: 'advanced-sidebar-head', children: [
      jsx('span', { children: 'Recent chats' }),
      query.isError && items.length ? jsx('span', { title: String(query.error?.message || ''), children: 'Not updating' }) : null,
      jsxs('button', {
        type: 'button', className: 'advanced-sidebar-toggle', 'aria-pressed': inboxOn, onClick: () => setInbox(!inboxOn),
        title: inboxOn ? 'Switch to the compact list' : 'Show the latest message under each chat',
        children: [jsx(Codicon, { name: 'inbox', size: 12 }), 'Inbox view']
      }),
      jsx('button', {
        type: 'button', className: 'advanced-sidebar-toggle', 'aria-pressed': !chatsHidden, onClick: () => setHideChats(!chatsHidden),
        title: chatsHidden ? 'Show the Chats panel' : 'Hide the Chats panel', 'aria-label': 'Chats panel',
        children: jsx(Codicon, { name: 'list-tree', size: 14 })
      }),
      jsx('button', {
        type: 'button', className: 'advanced-sidebar-toggle', onClick: newChat, title: 'New chat', 'aria-label': 'New chat',
        children: jsx(Codicon, { name: 'add', size: 14 })
      })
    ] }),
    jsxs('div', { className: 'advanced-sidebar-list', children: [
      query.isPending ? jsx('div', { className: 'advanced-sidebar-note', children: 'Loading…' }) : null,
      query.isError && !items.length
        ? jsx('div', { className: 'advanced-sidebar-note', role: 'alert', children: `Could not load chats: ${query.error?.message || 'unknown error'}` }) : null,
      query.isSuccess && !items.length ? jsx('div', { className: 'advanced-sidebar-note', children: `No chats in the last ${MAX_AGE_HOURS} hours.` }) : null,
      ...items.map(item => jsx(Row, { item, focused, open, connectionId }, `${item.row.profile || 'default'}/${item.row.id}`))
    ] })
  ] })
}

export default {
  id: ID,
  name: 'Advanced Sidebar',
  description: 'Recent chats: one list of active and recent chats across every profile, above the built-in Chats panel.',
  defaultEnabled: true,
  register(ctx) {
    storage = ctx.storage
    inbox = storage.get('inbox', false) === true
    hideChats = storage.get('hideChats', false) === true
    applyHideChats()
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    ctx.onDispose(() => {
      style.remove()
      document.documentElement.removeAttribute('data-advanced-sidebar-hide-chats')
    })
    ctx.registerMany([
      { id: 'pane', area: PANES_AREA, title: 'Recent', data: {
        placement: 'left', collapsible: true, hideOnly: true, height: '320px', minHeight: '120px',
        dock: { pane: 'sessions', pos: 'top' }
      }, render: () => jsx(RecentPane, {}) },
      { id: 'refresh', area: PALETTE_AREA, data: { id: `${ID}.refresh`, label: 'Refresh recent chats',
        keywords: ['recent', 'chats', 'active'], run: () => void queryClient.invalidateQueries({ queryKey: [ID] }) } },
      { id: 'inbox', area: PALETTE_AREA, data: { id: `${ID}.inbox`, label: 'Recent chats: toggle inbox view',
        keywords: ['recent', 'chats', 'inbox', 'preview', 'compact'], run: () => setInbox(!inbox) } },
      { id: 'chats-panel', area: PALETTE_AREA, data: { id: `${ID}.chats-panel`, label: 'Recent chats: show or hide the Chats panel',
        keywords: ['chats', 'agents', 'pinned', 'sidebar', 'show', 'hide'], run: () => setHideChats(!hideChats) } }
    ])
  }
}
