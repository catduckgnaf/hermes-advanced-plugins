// Hermes Desktop and its gateway as a plugin's calls meet them, for the page tests.
// Desktop (apps/desktop/src/store/gateway.ts, requestGatewayForAgent) adds `profile` to every call for a profile that
// rides the window's primary socket without being the primary profile. The gateway (tui_gateway/contracts, extra keys
// forbidden; gateway/session_controls.py, _PROFILE_IMPLICIT) takes that on session and prompt calls.
const TAKES = {
  'session.create': ['profile', 'request_id', 'source', 'hidden', 'title'],
  'prompt.submit': ['profile', 'session_id', 'text', 'submission_id'],
  'prompt.receipt': ['profile', 'session_id', 'admission_id'],
  'prompt.cancel': ['profile', 'session_id', 'admission_id']
}
const refusal = (reason, fields) => Object.assign(new Error(reason), { code: 4001, data: { reason, ...(fields ? { fields } : {}) } })

// conf: primary (the primary socket's own profile), own (profiles with their own socket), served (profiles the gateway
// serves). `answer` gives the result of an accepted session or prompt call.
export function connect(host, conf, answer) {
  const gateway = async (served, method, params) => {
    if (!TAKES[method]) throw Object.assign(new Error(`unknown method: ${method}`), { code: -32601 })
    if (params.profile && !served.includes(params.profile)) throw refusal('profile_mismatch')
    const extra = Object.keys(params).filter(k => !TAKES[method].includes(k))
    if (extra.length) throw refusal('invalid_params', extra)
    return answer(method, params)
  }
  host.requestProfile = async (route, method, params = {}) => {
    const rides = route.profile !== conf.primary && !conf.own.includes(route.profile)
    return gateway(conf.served, method, rides ? { ...params, profile: route.profile } : params)
  }
}
