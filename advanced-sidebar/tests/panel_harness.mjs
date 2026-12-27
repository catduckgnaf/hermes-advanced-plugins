// Runs the real plugin.js against a stubbed SDK and React and prints what the panel shows as one JSON line.
// The test writes the stubs (sdk.mjs, react.mjs, jsx.mjs) and plugin.mjs beside this file.
import { readFileSync } from 'node:fs'

const input = JSON.parse(readFileSync(new URL('./input.json', import.meta.url), 'utf8'))
const now = Date.now() / 1000
const rows = input.rows.map(({ ago, ...row }) => ({ ...row, last_active: now - ago }))
const attributes = new Set()
globalThis.document = {
  createElement: () => ({ remove() {} }),
  head: { append() {} },
  documentElement: {
    toggleAttribute: (name, on) => { on ? attributes.add(name) : attributes.delete(name) },
    removeAttribute: name => attributes.delete(name)
  }
}
const requests = []
globalThis.window = { hermesDesktop: { api: async request => {
  requests.push(request)
  const url = new URL(request.path, 'http://gateway.test')
  if (url.pathname === '/api/profiles/sessions') return { sessions: rows }
  return { messages: input.messages[url.pathname.split('/')[3]] || [] }
} } }

// useQuery: the first render starts the read, a render after it settled sees the data.
const cache = new Map()
globalThis.__useQuery = ({ queryKey, queryFn }) => {
  const key = JSON.stringify(queryKey)
  if (!cache.has(key)) {
    const entry = { isPending: true, isError: false, isSuccess: false }
    entry.done = queryFn().then(data => Object.assign(entry, { data, isPending: false, isSuccess: true }),
      error => Object.assign(entry, { error, isPending: false, isError: true }))
    cache.set(key, entry)
  }
  return cache.get(key)
}
const opened = []
let created = 0
globalThis.__host = {
  state: { connectionId: 'conn', focusedStoredSessionId: null },
  request: async method => {
    if (method !== 'session.active_list' || input.liveFails) throw new Error('unavailable')
    return { sessions: input.live }
  },
  openSession: async (id, options) => { opened.push([id, options.profile]) },
  newChat: async () => { created += 1 },
  notify() {}
}

const { default: plugin } = await import('./plugin.mjs')
const saved = { ...input.saved }
const disposers = []
let contributions = []
const start = () => {
  contributions = []
  plugin.register({
    storage: { get: (key, fallback) => key in saved ? saved[key] : fallback, set: (key, value) => { saved[key] = value } },
    onDispose: fn => disposers.push(fn),
    registerMany: items => contributions.push(...items)
  })
}
const flatten = node => {
  if (Array.isArray(node)) return node.flatMap(flatten)
  if (!node || typeof node !== 'object') return []
  if (typeof node.type === 'function') return flatten(node.type(node.props))
  return [node, ...flatten(node.props.children)]
}
const text = node => Array.isArray(node) ? node.map(text).join('') : typeof node === 'string' ? node
  : !node || typeof node !== 'object' ? '' : text(node.props.children)
const draw = async () => {
  const render = () => flatten(contributions.find(c => c.id === 'pane').render())
  for (let pass = 0; pass < 3; pass += 1) {
    render()
    await Promise.all([...cache.values()].map(entry => entry.done))
  }
  return render()
}
const byClass = (nodes, name) => nodes.filter(n => String(n.props.className || '').split(' ').includes(name))
const button = (nodes, label) => nodes.find(n => n.type === 'button' && (n.props['aria-label'] || text(n)) === label)
const command = id => contributions.find(c => c.id === id).data
const look = async () => {
  const nodes = await draw()
  return {
    heading: text(byClass(nodes, 'advanced-sidebar-head')[0]),
    titles: byClass(nodes, 'advanced-sidebar-title').map(text),
    states: byClass(nodes, 'advanced-sidebar-dot').map(n => n.props['data-state']),
    snippets: byClass(nodes, 'advanced-sidebar-snippet').map(text),
    notes: byClass(nodes, 'advanced-sidebar-note').map(text),
    chatsPressed: button(nodes, 'Chats panel').props['aria-pressed'],
    chatsHidden: attributes.has('data-advanced-sidebar-hide-chats'),
    messageReads: requests.filter(r => r.path.includes('/messages')).length,
    saved: { ...saved }
  }
}

const out = { id: plugin.id }
start()
out.commands = contributions.filter(c => c.area === 'palette').map(c => c.data.id)
out.first = await look()
out.listRequest = { ...requests[0], query: Object.fromEntries(new URL(requests[0].path, 'http://gateway.test').searchParams) }
if (input.interact) {
  button(await draw(), 'Inbox view').props.onClick()
  out.inboxOn = await look()
  command('inbox').run()
  out.inboxOff = await look()
  button(await draw(), 'Chats panel').props.onClick()
  out.hidden = await look()
  start() // the app restarts with the saved choice
  out.restarted = await look()
  command('chats-panel').run()
  out.shown = await look()
  command('chats-panel').run()
  disposers.forEach(fn => fn())
  out.hiddenAfterDispose = attributes.has('data-advanced-sidebar-hide-chats')
  const nodes = await draw()
  byClass(nodes, 'advanced-sidebar-row')[0].props.onClick()
  button(nodes, 'New chat').props.onClick()
  out.opened = opened
  out.created = created
}
console.log(JSON.stringify(out))
