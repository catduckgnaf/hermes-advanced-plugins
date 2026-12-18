// Advanced Inbox: one Desktop page for everything the advanced plugins used to send to Telegram, a section per
// source (Questions, Skills & memory, Cron, Kanban, Alerts). Questions (from Advanced Clarify) are answered
// with the same choices as the Telegram message; notices are read and cleared. Data and actions go through
// this plugin's backend (dashboard/plugin_api.py at /api/plugins/advanced-inbox/), which answers questions
// through Advanced Clarify's seam: an answer here also edits a Telegram message and carries back to Kanban.
import {
  atom, Badge, Button, EmptyState, ErrorState, GlyphSpinner, host, KANBAN_CARD_AREAS, ListRow, PALETTE_AREA,
  pluginSettingsHref, queryClient, relativeTime, ROUTES_AREA, SegmentedControl, SIDEBAR_NAV_AREA, SIDEBAR_NAV_PREFS_AREA,
  Textarea, useMutation, useQuery, useValue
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
.acl-inbox-list{display:flex;flex-direction:column}
.acl-item{position:relative;padding:12px 0 12px 16px;border-top:1px solid var(--ui-stroke-secondary);display:flex;flex-direction:column;gap:5px}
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

function wantsPopup(item, mode) {
  if (mode === 'everything') return true
  if (mode !== 'needs-you') return false
  return item.needs_you || item.level === 'error' || item.level === 'warning'
}

function Meta({ item, showSection }) {
  const bits = [item.profile, item.source && !['notice', 'script', item.section].includes(item.source) ? item.source : '',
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

function Item({ item, act, busy, showSection }) {
  const [revising, setRevising] = useState(false)
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const question = item.type === 'question'
  const answerable = question && (item.state === 'open' || item.state === 'snoozed')
  const send = (action, extra) => act({ key: item.key, action, count: item.count, ...extra })
  const options = question ? [...item.options].sort((a, b) => Number(b.recommended) - Number(a.recommended)) : []
  const long = (item.text || '').length > 280 || (item.text || '').split('\n').length > 4
  const onOpen = () => {
    setOpen(!open)
    if (!item.read) send('read')
  }

  return jsxs('article', { className: 'acl-item', 'data-state': item.state, 'data-read': item.read,
    'data-cleared': item.cleared, children: [
      !item.read && jsx('span', { className: 'acl-item-dot', 'aria-label': 'Unread' }),
      jsxs('div', { className: 'acl-item-main', role: 'button', tabIndex: 0, onClick: onOpen,
        onKeyDown: e => { if (e.key === 'Enter') onOpen() }, children: [
          jsx('h3', { className: 'acl-item-title', children: item.title }),
          jsx(Meta, { item, showSection }),
          item.text && jsx('div', { className: 'acl-item-text', 'data-clamp': long && !open, children: item.text }),
          question && item.why && jsxs('div', { className: 'acl-item-why', children: [jsx('b', { children: 'Why ' }), item.why] }),
          question && item.need && jsxs('div', { className: 'acl-item-why', children: [jsx('b', { children: 'Needed ' }), item.need] })
        ] }),
      question && (!answerable || item.state === 'snoozed') && STATE_LINE[item.state] &&
        jsx('div', { className: 'acl-item-status', children: STATE_LINE[item.state](item) }),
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
      !question && item.note && jsx('div', { className: 'acl-item-status', children: item.note }),
      !question && !item.cleared && jsxs('div', { className: 'acl-actions', children: [
        // Fix actions run in the plugin that posted the notice (POST /act, action fix); one click, one notice.
        ...(item.actions || []).map((a, n) => jsx(Button, { key: `fix-${a.id}`, size: 'sm',
          variant: n === 0 ? 'default' : 'outline', disabled: busy,
          onClick: () => send('fix', { fix: a.id }), children: a.label })),
        (item.actions || []).length > 0 && jsx('span', { className: 'acl-actions-sep', 'aria-hidden': true }),
        jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => send(item.read ? 'unread' : 'read'),
          children: item.read ? 'Mark unread' : 'Mark read' }),
        jsx(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => send('clear'), children: 'Clear' })
      ] })
    ] })
}

function InboxPage({ ctx }) {
  const [view, setView] = useState('waiting')
  const [showSettings, setShowSettings] = useState(false)
  const [section, setSection] = useState(() => ctx.storage.get('section', 'all'))
  const pick = id => { setSection(id); ctx.storage.set('section', id) }
  const [filter, setFilter] = useState(() => {
    const saved = ctx.storage.get('filter', 'any')
    return FILTER_QUERY[saved] === undefined ? 'any' : saved
  })
  const pickFilter = id => { setFilter(id); ctx.storage.set('filter', id) }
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
  // With a filter on, each tab counts what the filter keeps there; without one, what is unread.
  const tab = id => {
    const n = id === 'all' ? (filtered ? data?.matching : data?.unread)
      : (filtered ? sections[id]?.matching : sections[id]?.unread)
    const label = id === 'all' ? 'All' : (sections[id]?.label || SECTION_LABELS[id] || id)
    return { id, label: n ? `${label} ${n}` : label }
  }
  const unreadHere = items.filter(i => !i.read).length
  const readNotices = items.filter(i => i.type === 'notice' && i.read && !i.cleared).length

  const head = jsxs('header', { className: 'acl-inbox-head', children: [
    jsx('h2', { className: 'acl-inbox-title', children: 'Advanced Inbox' }),
    jsx('span', { className: 'acl-inbox-sub', children: data
      ? [data.needs_you ? `${data.needs_you} need${data.needs_you === 1 ? 's' : ''} you` : 'Nothing needs you',
          data.unread ? `${data.unread} unread` : ''].filter(Boolean).join(' · ')
      : '' }),
    query.isFetching && jsx(GlyphSpinner, { ariaLabel: 'Refreshing' }),
    jsx(Button, { size: 'sm', variant: showSettings ? 'secondary' : 'ghost', onClick: () => setShowSettings(v => !v),
      'aria-pressed': showSettings, children: 'Settings' }),
    jsx(SegmentedControl, { value: view, onChange: setView,
      options: [{ id: 'waiting', label: 'Waiting' }, { id: 'all', label: 'All' }] })
  ] })

  const bar = jsxs('div', { className: 'acl-inbox-bar', children: [
    jsx(SegmentedControl, { value: section, onChange: pick, options: SECTIONS.map(tab) }),
    jsx(SegmentedControl, { value: filter, onChange: pickFilter, options: FILTERS }),
    jsx('span', { className: 'acl-inbox-bar-fill' }),
    // Bulk actions work on the whole section; under Errors they would reach notices the filter hides.
    view === 'waiting' && filter !== 'errors' && jsx(Button, { size: 'sm', variant: 'ghost', disabled: bulk.isPending || !unreadHere,
      onClick: () => bulk.mutate({ action: 'read', section: scope }), children: 'Mark all read' }),
    view === 'waiting' && filter !== 'errors' && jsx(Button, { size: 'sm', variant: 'ghost', disabled: bulk.isPending || !readNotices,
      title: 'Clear the notices already read. Questions are never cleared in bulk.',
      onClick: () => bulk.mutate({ action: 'clear', section: scope }), children: 'Clear read' })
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
      jsx(Item, { item, busy: act.isPending, showSection: section === 'all', act: b => act.mutate(b) },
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
        action: jsx(Badge, { children: s.clarify ? 'Clarify on' : 'Clarify off' }) })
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
  description: 'Everything the advanced plugins used to send to Telegram, in one page: answer, approve, read, clear.',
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
              body: [item.section_label, item.text].filter(Boolean).join(' · ').slice(0, 240), activate: PATH })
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
