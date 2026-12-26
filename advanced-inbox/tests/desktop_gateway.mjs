// Hermes Desktop and its gateway as a plugin's calls meet them, for the page tests.
// Desktop (apps/desktop/src/store/gateway.ts, requestGatewayForAgent) adds `profile` to every call for a profile that
// rides the window's primary socket without being the primary profile. The gateway (tui_gateway/contracts, extra keys
// forbidden; gateway/session_controls.py, _PROFILE_IMPLICIT) takes that on session and prompt calls, and refuses any
// param on runtime.describe.
const TAKES = {
  'runtime.describe': [],
  'session.list': ['profile', 'limit'],
  'session.create': ['profile', 'request_id', 'source', 'hidden', 'title'],
  'prompt.submit': ['profile', 'session_id', 'text', 'submission_id'],
  'prompt.receipt': ['profile', 'session_id', 'admission_id'],
  'prompt.cancel': ['profile', 'session_id', 'admission_id']
}
const refusal = (reason, fields) => Object.assign(new Error(reason), { code: 4001, data: { reason, ...(fields ? { fields } : {}) } })

// conf: primary (the primary socket's own profile), own (profiles with their own socket), served (profiles the gateway
// serves), windowServes (the same for the window's active socket, when that is another process), caps.
// `answer` gives the result of an accepted session or prompt call; `sock` records calls on the window's socket.
export function connect(host, conf, sock, answer) {
  const gateway = async (served, method, params) => {
    if (!TAKES[method]) throw Object.assign(new Error(`unknown method: ${method}`), { code: -32601 })
    if (params.profile && method !== 'runtime.describe' && !served.includes(params.profile)) throw refusal('profile_mismatch')
    const extra = Object.keys(params).filter(k => !TAKES[method].includes(k))
    if (extra.length) throw refusal('invalid_params', extra)
    if (method === 'runtime.describe') return { capabilities: conf.caps }
    if (method === 'session.list') return { sessions: [], scope: 'live' }
    return answer(method, params)
  }
  host.requestProfile = async (route, method, params = {}) => {
    const rides = route.profile !== conf.primary && !conf.own.includes(route.profile)
    return gateway(conf.served, method, rides ? { ...params, profile: route.profile } : params)
  }
  host.getGateway = () => ({ request: async (method, params = {}) => {
    sock.push([method, params])
    return gateway(conf.windowServes || conf.served, method, params)
  } })
}
