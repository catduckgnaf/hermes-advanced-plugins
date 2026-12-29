"""Review all, the page half: the real ``desktop/plugin.js`` under node with a stubbed SDK (skipped without node)."""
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
const settle = async () => { for (let i = 0; i < 40; i++) await new Promise(r => setImmediate(r)) }
let rest, rpc, front, notes, answer
const reset = () => {
  rest = []; rpc = []; front = []; notes = []
  answer = { '/review-all': { ok: true, profile: 'kitchen', prompt: 'PROMPT', title: 'Inbox: Review all', count: 3 } }
  host.notify = m => notes.push(m.message)
  host.notifyError = (e, m) => notes.push(m)
  host.state = { connectionId: { get: () => 'c1' } }
  host.profileRoutes = async () => ['kitchen', 'garden'].map(p => ({ connectionId: 'c1', mode: 'local', profile: p, targetProfile: p }))
  host.openSession = async (id, o) => { front.push(['openSession', id, o.profile]) }
  host.composer = { submit: (id, text) => { front.push(['submit', id, text]); return true } }
  const conf = { primary: 'base', own: [], served: ['base', 'kitchen', 'garden'] }
  connect(host, conf, method => {
    if (method === 'session.create') return { session_id: 's1' }
    if (method === 'prompt.submit') return { admission_id: 'a1' }
    return { status: 'terminal', outcome: 'completed' }
  })
  const desktop = host.requestProfile
  host.requestProfile = (route, method, params) => { rpc.push([method, params]); return desktop(route, method, params) }
}
const store = {}
const ctx = { setTimeout: fn => { setImmediate(fn); return () => {} }, storage: { get: (k, d) => store[k] ?? d, set: (k, v) => { store[k] = v } },
  rest: async (path, opts) => { rest.push([path, opts?.body]); const a = answer[path]; return typeof a === 'function' ? a(opts.body) : a || { ok: true } } }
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
const notice = (key, over = {}) => ({ key, count: 1, type: 'notice', section: 'cron', level: 'error', state: 'notice', title: key, text: '',
  profile: 'garden', read: false, cleared: false, actions: [], run: null, earlier_run: null, ...over })
const daily = notice('skill-review:daily', { section: 'skill-review', level: 'info', actions: [{ id: 'review', label: 'Review all', kind: 'chat' }] })
const items = [notice('cron:a'), notice('cron:b'), daily]
const page = (review_all, saved = {}, over = {}) => {
  for (const k of Object.keys(store)) delete store[k]
  Object.assign(store, saved)
  globalThis.__query = { items, sections: {}, unread: 3, needs_you: 0, active_profile: 'home', clarify: true, telegram: true, delivering: true,
    spooled: 0, hidden_wait_released: 0, review_all, ...over }
  return mount(__t.InboxPage, { ctx })
}
const selection = t => all(t, n => n.props?.className === 'acl-inbox-selection')[0]
const bulk = t => all(t, n => n.props?.className === 'acl-inbox-bulk')[0]
const drawItem = t => { const p = all(t, n => n.type === __t.Item).find(n => n.props.item.key === daily.key).props; return names(mount(__t.Item, p)()) }

reset()
const off = page(false)(), on = page(true)()
out.off = [names(bulk(off)), drawItem(off).includes('Review all')]
out.on = [names(bulk(on)), drawItem(on).includes('Review all')]
out.variant = buttons(bulk(on)).map(b => b.props.variant || 'default')
out.title = buttons(bulk(on))[0].props.title
out.cron = names(bulk(page(true, { section: 'cron' })()))[0]
out.skills = names(bulk(page(true, { section: 'skill-review' })()))[0]
out.errors = names(bulk(page(true, { filter: 'errors' })()))
const empty = buttons(bulk(page(true, { section: 'kanban' })()))[0]
out.empty = [empty.props.children, empty.props.disabled]

const live = page(true, { section: 'cron', filter: 'unread' })
buttons(bulk(live()))[0].props.onClick()
out.pending = buttons(bulk(live()))[0].props.disabled
buttons(bulk(live()))[0].props.onClick()
await settle()
out.click = { rest, front, create: rpc.filter(c => c[0] === 'session.create').map(c => c[1]), sent: rpc.filter(c => c[0] === 'prompt.submit').length }
out.again = buttons(bulk(live()))[0].props.disabled

reset(); answer['/review-all'] = { ok: false, message: 'Nothing here to review.' }
await __t.reviewAll(ctx, { section: null, filter: 'any' }); out.refused = [front, rpc, notes]

// Several notices in one chat: the button names the profile it sends, also when the app cannot reach the notice's own.
out.many = []
for (const profile of ['garden', 'removed']) {
  reset()
  const one = notice('cron:one', { profile }), live = page(false, {}, { items: [one] })
  all(live(), n => n.type === __t.Item)[0].props.onSelect(one)
  const open = buttons(selection(live()))[0]
  open.props.onClick(); await settle()
  out.many.push([open.props.children, open.props.disabled, rest[0][0], rest[0][1].profile])
}

// The profile picker of the selection row, and how long a choice lasts.
reset(); globalThis.__profiles = ['default', 'garden', 'kitchen']
answer['/work-many'] = body => ({ ok: true, profile: body.profile, prompt: 'SEVERAL', skipped: [], notices: [] })
host.newChat = async p => { front.push(['newChat', p]) }
host.composer = { getDraft: async () => '', setDraft: async (id, text) => { front.push(['setDraft', id, text]); return true } }
const [a, b, c] = [notice('cron:a'), notice('cron:b'), notice('cron:c', { profile: 'kitchen' })]
const many = page(true, {}, { items: [a, b, c] })
const toggle = item => all(many(), n => n.type === __t.Item)[0].props.onSelect(item)
const opener = () => buttons(selection(many())).find(b => /^Open /.test(b.props.children)).props
const picker = () => all(selection(many()), n => n.type === __t.Select)[0]
const choose = p => picker().props.onValueChange(p)
const press = name => buttons(selection(many())).find(b => b.props.children === name).props.onClick()
const label = () => [opener().children, picker().props.value]
out.noSelection = selection(many()) === undefined
out.defaults = [a, c, b].map(item => { toggle(item); return label() })
out.offered = all(picker(), n => n.type === __t.SelectItem).map(n => n.props.value)
out.rows = [names(selection(many())), names(bulk(many())), all(bulk(many()), n => n === selection(many())).length]
choose('kitchen'); out.chosen = label()
toggle(b); out.keptOnRemove = label(); toggle(b); out.keptOnAdd = label()
opener().onClick(); await settle()
out.opened = [rest.find(r => r[0] === '/work-many')[1].profile, front, selection(many()) === undefined]
toggle(a); out.afterOpen = label()
choose('kitchen'); press('Unselect'); toggle(a); out.afterUnselect = label()
choose('kitchen'); toggle(a); toggle(a); out.afterLastRemoved = label()
choose('kitchen'); globalThis.__profiles = ['default', 'garden']; out.choiceGone = label()
console.log(JSON.stringify(out))
process.exit(0)
"""


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("review")
    names = [n.strip() for n in re.search(r"import\s*\{([^}]*)\}\s*from\s*'@hermes/plugin-sdk'", SRC).group(1).split(",") if n.strip()]
    special = {"atom": "v => { let x = v; return { get: () => x, set: n => { x = n } } }", "host": "{}",
               "queryClient": "{ invalidateQueries() {} }", "KANBAN_CARD_AREAS": "{ badges: 'b' }",
               "useQuery": "o => ({ data: o.queryKey[1] === 'profiles' ? (globalThis.__profiles || ['garden']) : globalThis.__query, isSuccess: true })",
               "useMutation": "() => ({ isPending: false, mutate() {} })"}
    (tmp / "sdk.mjs").write_text("\n".join(f"export const {n} = {special.get(n) or f'function {n}() {{ return null }}'}" for n in names))
    (tmp / "react.mjs").write_text("export const useState = v => globalThis.__useState(v)")
    (tmp / "jsx.mjs").write_text("export const jsx = (type, props, key) => ({ type, props, key }); export const jsxs = jsx")
    source = (SRC.replace("'@hermes/plugin-sdk'", "'./sdk.mjs'").replace("from 'react'", "from './react.mjs'")
              .replace("'react/jsx-runtime'", "'./jsx.mjs'"))
    (tmp / "plugin.mjs").write_text(source + "\nexport const __t = { InboxPage, Item, Button, Select, SelectItem, reviewAll }\n", encoding="utf-8")
    shutil.copy(Path(__file__).with_name("desktop_gateway.mjs"), tmp)
    (tmp / "run.mjs").write_text(HARNESS, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp, text=True, capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_off_the_notice_keeps_its_button_and_the_bar_has_none(page):
    assert page["off"] == [["Mark all read", "Clear read"], True]


def test_on_there_is_one_review_all_beside_mark_all_read_as_the_primary_action(page):
    assert page["on"] == [["Review all 3", "Mark all read", "Clear read"], False]
    assert page["variant"] == ["default", "ghost", "ghost"] and "3 items" in page["title"]


def test_it_follows_the_tab_and_filter(page):
    assert page["cron"] == "Review all 2" and page["skills"] == "Review all 1"
    assert page["errors"] == ["Review all 3"]  # the bulk buttons stay hidden there
    assert page["empty"] == ["Review all", True]


def test_one_click_submits_one_prompt_to_the_chat_it_created(page):
    click = page["click"]
    assert click["rest"] == [["/review-all", {"section": "cron", "filter": "unread", "wait_released": False}]]
    assert click["create"] == [{"source": "tool", "hidden": False, "title": "Inbox: Review all", "profile": "kitchen"}]
    assert click["front"] == [["openSession", "s1", "kitchen"], ["submit", "s1", "PROMPT"]] and click["sent"] == 0
    assert page["pending"] is True and page["again"] is False


def test_a_refused_review_opens_nothing_and_says_why(page):
    assert page["refused"] == [[], [], ["Nothing here to review."]]


def test_the_batch_button_opens_the_profile_it_names(page):
    assert page["many"] == [["Open 1 in one chat in garden", False, "/work-many", "garden"],
                            ["Open 1 in one chat in home", False, "/work-many", "home"]]


def test_a_mixed_selection_starts_where_most_of_it_belongs_else_in_default(page):
    assert page["defaults"] == [["Open 1 in one chat in garden", "garden"], ["Open 2 in one chat in default", "default"],
                                ["Open 3 in one chat in garden", "garden"]]


def test_the_picked_profile_is_offered_kept_while_the_selection_changes_and_opened(page):
    assert page["offered"] == ["default", "garden", "kitchen"]
    assert page["chosen"] == ["Open 3 in one chat in kitchen", "kitchen"]
    assert page["keptOnRemove"] == ["Open 2 in one chat in kitchen", "kitchen"] and page["keptOnAdd"] == page["chosen"]
    assert page["opened"] == ["kitchen", [["newChat", "kitchen"], ["setDraft", "new", "SEVERAL"]], True]


def test_the_picked_profile_is_forgotten_once_the_selection_is_empty_or_it_cannot_be_reached(page):
    fresh = ["Open 1 in one chat in garden", "garden"]
    assert page["afterOpen"] == page["afterUnselect"] == page["afterLastRemoved"] == page["choiceGone"] == fresh


def test_selection_actions_have_their_own_row_apart_from_the_section_actions(page):
    selected, section, nested = page["rows"]
    assert selected == ["Open 3 in one chat in garden", "Mark read", "Snooze 1d", "Clear", "Unselect"]
    assert section == ["Review all 3", "Mark all read", "Clear read"] and nested == 0
    assert page["noSelection"] is True


def test_the_first_row_moves_its_checkbox_as_far_as_its_title_and_dot():
    def px(selector, prop):
        rule = re.search(r"^" + re.escape(selector) + r"\{([^}]*)\}", SRC, re.M)
        assert rule, selector
        return int(re.search(rf"(?:^|;){prop}:(\d+)px", rule.group(1)).group(1))

    title = px(".acl-item", "padding") - px(".acl-item:first-child", "padding-top")
    assert title == px(".acl-item-dot", "top") - px(".acl-item:first-child .acl-item-dot", "top")
    assert title == px(".acl-item-select", "top") - px(".acl-item:first-child .acl-item-select", "top")
